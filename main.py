"""小满的歌 · AstrBot 点歌插件（客户端版）。

这个插件是「小满的歌」桌面软件的客户端：
  软件本体（Windows 安装包）负责搜歌、学歌、修音、换声、歌库和界面；
  插件只做一件事——把群里的点歌请求转给它，学好后把成品发回群。

所以：先装「小满的歌」软件（双击安装、自带的那个界面），再装这个插件。
插件里不用配任何路径、不用下模型，连不上就提示用户去开软件。

群里发：
  唱 晴天          → 搜歌 → 学 → 成品发回群
  发歌 晴天        → 把已经学好的成品补发一次
  唱歌状态         → 看软件在不在、准备好没有
"""

import asyncio
import json
import os
import re
import tempfile
import time

import aiohttp

from astrbot.api import logger
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.message_components import File, Record
from astrbot.api.star import Context, Star, register

try:
    from astrbot.core.message.message_event_result import MessageChain
except Exception:  # 旧/新版差异兜底
    MessageChain = None

PLUGIN_NAME = "xiaoman_sing"
# AstrBot WebUI 里实际显示的插件名（metadata.yaml 的 name）——「点歌设置」页面的 Web API 用它做前缀
WEB_PLUGIN_NAME = "astrbot_plugin_xiaoman_sing"
COMMANDS = ("唱", "点歌", "来一首", "翻唱")
try:
    from .commands import parse_command, parse_play, natural_song, wants_song, similar, looks_pick, match_hit, hit_line, flat, _hit_up
except ImportError:  # 本地自测：直接按目录导入
    from commands import parse_command, parse_play, natural_song, wants_song, similar, looks_pick, match_hit, hit_line, flat, _hit_up
BASE = "/api/dsh-xiaoman-cover"


def _access_file() -> str:
    """2026-12-24 接入审核：软件的数据目录（access.json 在这）。与软件同一套环境变量约定。"""
    d = os.environ.get("XIAOMAN_DATA_DIR") or os.environ.get("XIAOMAN_SING_HOME") or os.environ.get("DSH_SING_HOME")
    if not d:
        root = os.environ.get("XIAOMAN_HOME") or os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")
        d = os.path.join(root, "dsh-xiaoman-cover")
    return os.path.join(d, "access.json")


def access_headers() -> dict:
    """读软件生成的 access.json 里「astrbot」这个接入的密钥，随请求带上；用户在软件「更多 → 接入记录」里允许后才会放行。"""
    try:
        import json
        with open(_access_file(), "r", encoding="utf-8") as f:
            j = json.load(f)
        for c in j.get("clients") or []:
            if c.get("id") == "astrbot" and c.get("token"):
                return {"x-xiaoman-client": "astrbot", "x-xiaoman-token": str(c["token"])}
    except Exception:
        pass
    return {}


_AUDIO_EXT = re.compile(r"\.(flac|wav|mp3|m4a|ogg|aac|ape)$", re.I)


def _flat(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _local_audio(dirs, want: str, depth: int = 0):
    """2026-12-24：在本地无损库里找这首歌的音源（与 QQ 点歌插件 localAudio 同规则）：文件名像歌名就算，最多翻 4 层；找不到返回 None。"""
    q = _flat(want)
    if not q or not dirs:
        return None
    found = []
    for d in dirs:
        try:
            names = os.listdir(d)
        except Exception:
            continue
        for name in names:
            p = os.path.join(d, name)
            try:
                is_dir = os.path.isdir(p)
            except Exception:
                continue
            if is_dir:
                if depth < 4:
                    sub = _local_audio([p], want, depth + 1)
                    if sub:
                        found.append(sub)
                continue
            if not _AUDIO_EXT.search(name):
                continue
            stem = _flat(os.path.splitext(name)[0])
            if stem == q or q in stem or stem in q:
                found.append(p)
    if not found:
        return None
    found.sort(key=lambda x: len(os.path.basename(x)))
    return found[0]


def _chain(*components):
    if MessageChain is None:
        return None
    return MessageChain(list(components))


@register(PLUGIN_NAME, "小满", "小满的歌点歌：调桌面软件学歌，成品发回群", "0.5.0")
class XiaomanSing(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        # 2026-12-28（0.5.0，对齐 DSH「小满的 QQ」点歌）：版本候选待选 / 冷却
        self._pending = {}   # chat → {hits, query, at}
        self._cooling = {}   # 歌名（flat）→ 上次点它的时间
        # 2026-12-24：给 AstrBot WebUI 的「点歌设置」页面（views/settings）提供读写接口
        try:
            context.register_web_api(
                f"/{WEB_PLUGIN_NAME}/settings",
                self.page_settings,
                ["GET", "POST"],
                "点歌设置：允许点歌的群 / 私聊 QQ 号 / 发出去的方式",
            )
        except Exception as e:
            logger.warning(f"[xiaoman_sing] 注册点歌设置接口失败：{e}")

    # ---------- 配置 ----------
    def _cfg(self, key, default=None):
        v = self.config.get(key, default)
        return v if v is not None else default

    @staticmethod
    def _id_list(value) -> list:
        """把逗号分隔的字符串 / 列表规整成去重的号码列表（群号、QQ 号都是 5–12 位数字）。"""
        if isinstance(value, str):
            raw = re.split(r"[\s,，;；]+", value)
        elif isinstance(value, (list, tuple)):
            raw = [str(x) for x in value]
        else:
            raw = []
        out = []
        for item in raw:
            s = str(item).strip()
            if not s:
                continue
            if not re.fullmatch(r"\d{5,12}", s):
                raise ValueError(f"「{s}」不是一串数字（5–12 位）")
            if s not in out:
                out.append(s)
        return out

    def _settings_view(self) -> dict:
        """插件配置 → 「点歌设置」页面用的形状（与 DSH QQ 点歌插件的设置数据同名）。"""
        def split_ids(key):
            return [x.strip() for x in re.split(r"[\s,，;；]+", str(self._cfg(key, "") or "")) if x.strip()]

        priv = split_ids("private_whitelist")
        return {
            "allowGroups": split_ids("group_whitelist"),
            "allowPrivate": bool(priv),
            "privateIds": priv,
            "sendAs": "voice" if str(self._cfg("send_mode", "voice")).lower() == "voice" else "file",
            "serverUrl": str(self._cfg("server_url", "http://127.0.0.1:17890") or "http://127.0.0.1:17890"),
        }

    async def page_settings(self):
        """AstrBot WebUI「点歌设置」页面的后端：GET 读当前配置，POST 校验后写回插件配置（立即生效）。"""
        from astrbot.api.web import error_response, json_response, request

        if str(getattr(request, "method", "GET")).upper() == "POST":
            body = await request.json(default={})
            if not isinstance(body, dict):
                return error_response("请求格式不对")
            try:
                cur = self._settings_view()
                groups = self._id_list(body.get("allowGroups", cur["allowGroups"]))
                priv = self._id_list(body.get("privateIds", cur["privateIds"]))
                if "allowPrivate" in body and not body.get("allowPrivate"):
                    priv = []
                send_as = str(body.get("sendAs", cur["sendAs"]) or cur["sendAs"]).lower()
                if send_as not in ("voice", "file"):
                    raise ValueError("发出去的方式只能是「语音条」或「只发文件」")
                url = str(body.get("serverUrl", cur["serverUrl"]) or cur["serverUrl"]).strip().rstrip("/")
                if not re.match(r"^https?://[^\s/]+", url):
                    raise ValueError("软件地址要以 http:// 或 https:// 开头")
            except ValueError as e:
                return error_response(str(e))
            updates = {
                "group_whitelist": ",".join(groups),
                "private_whitelist": ",".join(priv),
                "send_mode": send_as,
                "server_url": url,
            }
            try:
                save_async = getattr(self.config, "save_config_async", None)
                if callable(save_async):
                    await save_async(updates)
                else:
                    self.config.update(updates)
                    save = getattr(self.config, "save_config", None)
                    if callable(save):
                        save()
            except Exception as e:
                return error_response(f"保存失败：{e}")
            logger.info(f"[xiaoman_sing] 点歌设置已保存：群 {len(groups)} 个，私聊 {len(priv)} 个，发出去 {send_as}")
        return json_response({"ok": True, "settings": self._settings_view()})

    @property
    def server(self) -> str:
        return str(self._cfg("server_url", "http://127.0.0.1:17890")).rstrip("/")

    @property
    def send_voice(self) -> bool:
        return str(self._cfg("send_mode", "file")).lower() == "voice"

    def _platform(self, event: AstrMessageEvent) -> str:
        for attr in ("platform_name", "platform_id"):
            v = getattr(event, attr, None)
            if v:
                return str(v).lower()
        try:
            return str(event.platform_meta.name).lower()
        except Exception:
            try:
                return str(getattr(event, "platform", "")).lower()
            except Exception:
                return ""

    def _allowed(self, event: AstrMessageEvent) -> bool:
        # AstrBot 自带的 WebChat（WebUI 里聊天）是主人自己用，不走白名单
        if "webchat" in self._platform(event):
            return True
        # 群里：只认白名单（留空 = 所有群都不响应，防止机器人被拉进陌生群乱用）
        gid = ""
        try:
            gid = str(event.get_group_id() or "").strip()
        except Exception:
            pass
        if gid and gid.isdigit():
            raw = str(self._cfg("group_whitelist", "") or "").strip()
            if not raw:
                return False
            return gid in {x.strip() for x in raw.split(",") if x.strip()}
        # 私聊：只认白名单（留空 = 谁私聊都不响应，防止别人拿你的账号点歌）
        raw = str(self._cfg("private_whitelist", "") or "").strip()
        if not raw:
            return False
        try:
            uid = str(event.get_sender_id() or "")
        except Exception:
            return False
        return uid in {x.strip() for x in raw.split(",") if x.strip()}

    def _params_summary(self, st: dict) -> str:
        """把 /studio 里软件当前生效的参数压缩成一行（与软件端同源，不在这里另存默认值）。"""
        r = st.get("recipe") or {}
        steps = (r.get("use") or {}).get("steps") or []
        ids = [x.get("id") if isinstance(x, dict) else str(x) for x in steps]
        voice = st.get("voice") or ""
        vname = next((v.get("name") for v in (st.get("voices") or []) if v.get("id") == voice), None) or voice or "默认音色"

        def fmt(n):
            return str(round(float(n), 2)) if isinstance(n, (int, float)) else "—"

        return (f"当前参数：{r.get('name') or '默认配方'}（{len(ids)} 步）· 音色 {vname}"
                f" · 和声 {fmt(st.get('harmonyMix'))} / 伴奏 {fmt(st.get('accompanimentMix'))}"
                f" · 音高 {str(st.get('pitchEngine') or '—').upper()} · 分离 {str(st.get('separatorEngine') or '—').upper()}"
                f" · 听词 {str(st.get('lyricsEngine') or '—')}")

    async def _song_duration(self, song_id: str) -> float:
        try:
            lb = await self._get("library", timeout=8)
            for s in lb.get("songs") or []:
                if str(s.get("id")) == str(song_id):
                    return float(s.get("durationSec") or 0)
        except Exception:
            pass
        return 0.0

    # ---------- HTTP ----------
    async def _get(self, path: str, query: str = "", timeout: float = 15):
        url = f"{self.server}{BASE}/{path}" + (f"?{query}" if query else "")
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                return await r.json(content_type=None)

    async def _post(self, path: str, body: dict | None = None, timeout: float = 30):
        url = f"{self.server}{BASE}/{path}"
        headers = access_headers()
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body or {}, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                return await r.json(content_type=None)

    async def _online(self) -> bool:
        try:
            d = await self._get("studio", timeout=3)
            return bool(d.get("ok"))
        except Exception:
            return False

    def _local_dirs(self) -> list:
        """本地无损曲库目录：只读本插件自己的配置 local_dirs（逗号分隔或列表）；留空 = 不找本地无损库。
        放原曲时没有本地库就发软件歌库里已有的原曲；点新歌时直接去 B 站搜。不读别的插件/软件的设置文件。"""
        v = self._cfg("local_dirs")
        if isinstance(v, str) and v.strip():
            arr = [x.strip() for x in re.split(r"[\s,，;；]+", v) if x.strip()]
            if arr:
                return arr
        if isinstance(v, list) and v:
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    def _find_local(self, query: str):
        try:
            return _local_audio(self._local_dirs(), query)
        except Exception:
            return None

    def _ffmpeg(self) -> str:
        """ffmpeg 路径：配置 ffmpeg_path → 小满的歌「一键准备」装好的（Windows: <数据目录>/engine/bin/ffmpeg.exe；Linux: engine/bin/ffmpeg 无后缀）→ PATH 里的 ffmpeg。"""
        v = str(self._cfg("ffmpeg_path", "") or "").strip()
        if v and os.path.exists(v):
            return v
        # 2026-12-28：Linux 一键准备装的是 engine/bin/ffmpeg（无 .exe）、Windows 是 ffmpeg.exe —— 两个都找，平台对应的排前面
        names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg", "ffmpeg.exe")
        dirs = []
        try:
            import json
            d = os.environ.get("XIAOMAN_DATA_DIR") or os.environ.get("XIAOMAN_SING_HOME") or os.environ.get("DSH_SING_HOME")
            if not d:
                root = os.environ.get("XIAOMAN_HOME") or os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")
                d = os.path.join(root, "dsh-xiaoman-cover")
            try:
                with open(os.path.join(d, "settings.json"), "r", encoding="utf-8") as f:
                    sd = json.load(f)
                if isinstance(sd.get("engineDir"), str) and sd["engineDir"]:
                    dirs.append(os.path.join(sd["engineDir"], "bin"))
            except Exception:
                pass
            dirs.append(os.path.join(d, "engine", "bin"))
        except Exception:
            pass
        for dn in dirs:
            for n in names:
                c = os.path.join(dn, n)
                if os.path.exists(c):
                    return c
        return "ffmpeg"

    async def _download(self, song_id: str) -> str | None:
        """从软件里把成品下到本地临时文件（QQ 发文件要本地路径）。按真实格式取后缀：mp3 直接发，flac 有 ffmpeg 就转 mp3，没有就按 .flac 发。"""
        url = f"{self.server}{BASE}/audio?id={song_id}"
        fd, raw = tempfile.mkstemp(suffix=".bin")
        os.close(fd)
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, timeout=aiohttp.ClientTimeout(total=120)) as r:
                    if r.status != 200:
                        return None
                    with open(raw, "wb") as f:
                        async for chunk in r.content.iter_chunked(256 * 1024):
                            f.write(chunk)
            if os.path.getsize(raw) <= 1024:
                return None
            with open(raw, "rb") as f:
                magic = f.read(4)
            if magic == b"fLaC":
                mp3p = raw + ".mp3"
                made = False
                try:
                    proc = await asyncio.create_subprocess_exec(self._ffmpeg(), "-v", "error", "-y", "-i", raw, "-b:a", "320k", "-f", "mp3", mp3p)
                    await proc.wait()
                    if proc.returncode == 0 and os.path.exists(mp3p) and os.path.getsize(mp3p) > 1024:
                        made = True
                except Exception as e:
                    logger.warning(f"[xiaoman_sing] flac 转 mp3 失败（按 .flac 原样发）：{e}")
                if made:
                    try: os.unlink(raw)
                    except Exception: pass
                    return mp3p
                try: os.unlink(mp3p)
                except Exception: pass
                flacp = raw + ".flac"
                os.replace(raw, flacp)
                return flacp
            ext = ".wav" if magic == b"RIFF" else ".mp3"
            out = raw + ext
            os.replace(raw, out)
            return out
        except Exception as e:
            logger.warning(f"[xiaoman_sing] 下载成品失败：{e}")
            try: os.unlink(raw)
            except Exception: pass
            return None

    async def _push(self, event: AstrMessageEvent, *components):
        chain = _chain(*components)
        if chain is None:
            return
        names = ",".join(type(c).__name__ for c in components)
        logger.info(f"[xiaoman_sing] push {names} -> {event.unified_msg_origin}")
        try:
            await self.context.send_message(event.unified_msg_origin, chain)
        except Exception as e:
            logger.warning(f"[xiaoman_sing] 推送失败：{e}")

    # ---------- 命令 ----------
    @filter.command("唱")
    async def sing(self, event: AstrMessageEvent, query: str = ""):
        async for r in self._sing_flow(event, query):
            yield r

    # ---------- 自由文本点歌（0.5.0：对齐 DSH「小满的 QQ」点歌的指令规则） ----------
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_plain(self, event: AstrMessageEvent):
        try:
            if event.get_extra("_consumed_wake_prefix"):
                return  # 带 / 前缀的交给上面的标准命令（/唱 爱就爱），这里不抢
            if event.get_extra("_xiaoman_cmd_flow"):
                return  # 这次消息已由命令入口（唱/点歌/来一首/翻唱）处理过，别再处理第二遍
        except Exception:
            pass
        try:
            text = (event.message_str or "").strip()
        except Exception:
            return
        if not text or text.startswith("/"):
            return
        if not self._allowed(event):
            return
        chat = self._chat_key(event)
        pend = self._pending.get(chat)
        fresh = bool(pend and time.time() - pend.get("at", 0) < self._cfg_int("pick_timeout_min", 10, 1, 120) * 60)
        if fresh:
            n = match_hit(text, pend["hits"])
            if n is not None:
                try:
                    event.set_extra("_xiaoman_plain_flow", True)
                except Exception:
                    pass
                self._pending.pop(chat, None)
                if n == 0:
                    yield event.plain_result("好，这次不学了")
                    try:
                        event.stop_event()
                    except Exception:
                        pass
                    return
                async for r in self._learn_hit(event, pend["query"], pend["hits"][n - 1]):
                    yield r
                self._cooling[flat(pend["query"])] = time.time()
                try:
                    event.stop_event()
                except Exception:
                    pass
                return
            if looks_pick(text) and not parse_command(text, COMMANDS):
                names = "\n".join(f"{k + 1}. {h.get('title') or ''}（{_hit_up(h)}）" for k, h in enumerate(pend["hits"]))
                yield event.plain_result(f"这 {len(pend['hits'])} 个里没有你说的那个。回数字选，或者回「唱 新歌名」重新点：\n" + names)
                try:
                    event.stop_event()
                except Exception:
                    pass
                return
            if not (parse_command(text, COMMANDS) or natural_song(text) or parse_play(text) or wants_song(text)):
                return  # 闲聊，不动待选
        elif pend:
            self._pending.pop(chat, None)
        q = parse_command(text, COMMANDS) or natural_song(text)
        if q:
            try:
                event.set_extra("_xiaoman_plain_flow", True)
            except Exception:
                pass
            async for r in self._ask(event, q):
                yield r
            try:
                event.stop_event()
            except Exception:
                pass
            return
        play = parse_play(text)
        if play:
            try:
                event.set_extra("_xiaoman_plain_flow", True)
            except Exception:
                pass
            async for r in self._play_original(event, play):
                yield r
            try:
                event.stop_event()
            except Exception:
                pass
            return
        if wants_song(text):
            yield event.plain_result("想听哪首？直接说「唱 歌名」，比如「唱 晴天」")
            try:
                event.stop_event()
            except Exception:
                pass

    @filter.command("点歌")
    async def sing2(self, event: AstrMessageEvent, query: str = ""):
        async for r in self._sing_flow(event, query):
            yield r

    @filter.command("来一首")
    async def sing3(self, event: AstrMessageEvent, query: str = ""):
        async for r in self._sing_flow(event, query):
            yield r

    @filter.command("翻唱")
    async def sing4(self, event: AstrMessageEvent, query: str = ""):
        async for r in self._sing_flow(event, query):
            yield r

    @filter.command("发歌")
    async def resend(self, event: AstrMessageEvent, query: str = ""):
        if not self._allowed(event):
            yield event.plain_result("这个群不在点歌白名单里。")
            return
        if not await self._online():
            yield event.plain_result("小满的歌软件没开着。先打开它（桌面上的「小满的歌」），点一次「一键准备」。没装的话到这里下载：https://github.com/xiaomanla2026/xiaoman-sing-app/releases/latest")
            return
        key = (query or "").strip()
        if not key:
            yield event.plain_result("用法：/发歌 <歌名 或 歌曲 id>")
            return
        try:
            d = await self._get("library")
            songs = d.get("songs") or []
        except Exception as e:
            yield event.plain_result(f"读歌库失败：{e}")
            return
        hit = None
        for s in songs:
            if key == s.get("id") or key == s.get("title") or (key in (s.get("title") or "")):
                hit = s
                break
        if not hit:
            yield event.plain_result(f"歌库里没有「{key}」。")
            return
        path = await self._download(hit["id"])
        if not path:
            yield event.plain_result("下载成品失败。")
            return
        dur = float(hit.get("durationSec") or 0)
        ext = os.path.splitext(path)[1].lstrip(".") or "mp3"
        if self.send_voice and dur and dur <= 600 and ext == "mp3":
            await self._push(event, Record(file=path))
        else:
            await self._push(event, File(name=f"{hit.get('title') or hit['id']}.{ext}", file=path))
        yield event.plain_result(f"补发《{hit.get('title') or hit['id']}》。")

    @filter.command("唱歌状态")
    async def status(self, event: AstrMessageEvent):
        try:
            d = await self._get("studio", timeout=5)
        except Exception:
            yield event.plain_result("小满的歌软件没开着。先打开它（桌面「小满的歌」）。没装的话到这里下载：https://github.com/xiaomanla2026/xiaoman-sing-app/releases/latest")
            return
        if not d.get("ok"):
            yield event.plain_result(f"软件回了个错误：{d.get('error') or '未知'}")
            return
        if d.get("ready"):
            n = "?"
            try:
                lb = await self._get("library")
                n = len(lb.get("songs") or [])
            except Exception:
                pass
            yield event.plain_result(f"软件开着，一切就绪，歌库 {n} 首。发「唱 歌名」就能点。\n" + self._params_summary(d))
        else:
            needs = d.get("needs") or []
            lines = [f"· {x.get('name')}（{round((x.get('bytes') or 0) / 1e9, 1)} GB）" for x in needs]
            yield event.plain_result("软件开着，但环境还没准备好：\n" + "\n".join(lines)
                                     + "\n在软件里打开「更多 → 设置（学歌配置）」点「一键准备」（可选推荐/快速/轻量三档）。")

    @filter.command("导入音色")
    async def import_voice(self, event: AstrMessageEvent, path: str = "", name: str = ""):
        path = (path or "").strip().strip('"')
        if not path:
            yield event.plain_result("用法：/导入音色 <model.pth 的完整路径> [名字]（路径要在装软件那台机器上）")
            return
        try:
            d = await self._post("voice-import", {"path": path, "name": (name or "").strip() or None}, timeout=60)
        except Exception as e:
            yield event.plain_result(f"导入失败：{e}")
            return
        if d.get("ok"):
            yield event.plain_result("导入成功。以后学歌就用这个声音。")
        else:
            yield event.plain_result(f"导入失败：{d.get('error') or '未知'}")

    # ---------- 流程 ----------
    async def _wait_job(self, jid: str, deadline_sec: float = 3600) -> tuple[str | None, str]:
        """等一首歌学完：轮询 /jobs（每 4 秒）。返回 (失败原因, 提示)；成功失败原因为 None。
        提示 = 新版主插件的 job.warning（多人/双人合唱拆不干净等）或 label 里的「注意：…」后缀（如换声失败、成品是原唱）。"""
        end = time.time() + deadline_sec
        last = ""
        while time.time() < end:
            await asyncio.sleep(4)
            try:
                jr = await self._get("jobs", timeout=15)
            except Exception:
                continue
            job = next((j for j in (jr.get("jobs") or []) if j.get("id") == jid), None)
            if not job:
                continue
            cur = f"{job.get('state')}:{job.get('label')}"
            if cur != last:
                last = cur
                logger.info(f"[xiaoman_sing] {jid} {cur}")
            if job.get("state") == "failed":
                return (job.get("reason") or "学歌失败"), ""
            if job.get("state") == "done":
                warn = str(job.get("warning") or "").strip()
                if not warn:
                    label = str(job.get("label") or "")
                    if "注意：" in label:
                        warn = label.split("注意：", 1)[1].rstrip("）) ").strip()
                return None, warn
        return "学习超时", ""

    def _chat_key(self, event: AstrMessageEvent) -> str:
        try:
            gid = str(event.get_group_id() or "").strip()
        except Exception:
            gid = ""
        if gid:
            return gid
        try:
            return "p:" + str(event.get_sender_id() or "")
        except Exception:
            return "p:?"

    def _cfg_int(self, key, default, lo, hi) -> int:
        try:
            v = int(float(self._cfg(key, default)))
        except Exception:
            v = default
        return max(lo, min(hi, v))

    async def _studio_or_msg(self, event: AstrMessageEvent):
        """取 /studio 并检查就绪；返回 (st, 错误文案)。"""
        try:
            st = await self._get("studio", timeout=5)
        except Exception:
            return None, "小满的歌软件没开着。先打开它（桌面「小满的歌」）。没装的话到这里下载：https://github.com/xiaomanla2026/xiaoman-sing-app/releases/latest"
        if not st.get("ok"):
            return None, f"软件回了个错误：{st.get('error') or '未知'}"
        if not st.get("ready"):
            needs = st.get("needs") or []
            lines = [f"· {x.get('name')}（{round((x.get('bytes') or 0) / 1e9, 1)} GB）" for x in needs]
            return None, "软件开着，但学歌环境还没准备好：\n" + "\n".join(lines) + "\n在软件里打开「更多 → 设置（学歌配置）」点「一键准备」（可选推荐/快速/轻量三档）。"
        return st, None

    async def _send_song_file(self, event: AstrMessageEvent, path: str, title: str, dur: float = 0.0):
        """和旧版同一套发送：语音条（≤600 秒的 mp3）或文件。"""
        ext = os.path.splitext(path)[1].lstrip(".") or "mp3"
        if self.send_voice and dur and dur <= 600 and ext == "mp3":
            await self._push(event, Record(file=path))
        else:
            await self._push(event, File(name=f"{title}.{ext}", file=path))

    async def _play_original(self, event: AstrMessageEvent, name: str):
        """「放 歌名」= 只放原曲（本地无损库优先，其次软件歌库里的 original），不学、不搜。"""
        st, err = await self._studio_or_msg(event)
        if err:
            yield event.plain_result(err)
            return
        local = self._find_local(name)
        if local:
            ext = os.path.splitext(local)[1].lstrip(".") or "flac"
            title = os.path.splitext(os.path.basename(local))[0]
            yield event.plain_result(f"放原曲《{title}》（本地无损）")
            await self._push(event, File(name=f"{title}.{ext}", file=local))
            return
        try:
            lb = await self._get("library", timeout=10)
            songs = lb.get("songs") or []
        except Exception:
            songs = []
        hit = None
        for x in songs:
            if x.get("kind") != "original":
                continue
            t = flat(x.get("title"))
            want = flat(name)
            if t and want and (t == want or (len(t) >= 3 and t in want) or (len(want) >= 3 and want in t)):
                hit = x
                break
        if hit:
            path = await self._download(str(hit.get("id")))
            if path:
                title = str(hit.get("title") or name)
                await self._push(event, File(name=f"{title}.{os.path.splitext(path)[1].lstrip('.') or 'mp3'}", file=path))
                yield event.plain_result(f"放原曲《{title}》。")
                return
        yield event.plain_result(f"歌库里没有《{name}》的原曲。想听的话点一首「唱 {name}」，我学完唱给你。")

    async def _ask(self, event: AstrMessageEvent, q: str):
        """点歌主流程（对齐 DSH cover 0.2.x）：冷却 → 已学直发 → 本地无损 → 搜索 → 1 个直学 / 多个列候选。"""
        q = (q or "").strip()
        if not q:
            yield event.plain_result("要点什么歌？比如「唱 晴天」。")
            return
        if not self._allowed(event):
            yield event.plain_result("这个群不在点歌白名单里。")
            return
        chat = self._chat_key(event)
        want = flat(q)
        cd = self._cfg_int("cooldown_min", 30, 0, 1440)
        if cd and time.time() - self._cooling.get(want, 0) < cd * 60:
            yield event.plain_result(f"《{q}》刚唱过，等会儿再点")
            return
        st, err = await self._studio_or_msg(event)
        if err:
            yield event.plain_result(err)
            return
        # 0) 已经会唱的：直接发（省一次学）
        songs = []
        try:
            lb = await self._get("library", timeout=10)
            songs = lb.get("songs") or []
        except Exception:
            songs = []
        known = None
        for sn in songs:
            if sn.get("kind") == "original":
                continue
            t = flat(sn.get("title"))
            if t and want and (t == want or (len(t) >= 3 and t in want) or (len(want) >= 3 and want in t)):
                known = sn
                break
        if known:
            path = await self._download(str(known.get("id")))
            if path:
                ver = f"（{known.get('artist')}版）" if known.get("artist") else ""
                yield event.plain_result(f"这首我会{ver}，直接唱《{known.get('title')}》")
                await self._send_song_file(event, path, str(known.get("title") or q), float(known.get("durationSec") or 0))
                self._cooling[want] = time.time()
                return
        # 1) 本地无损库优先（同 DSH）；没有再去 B 站搜
        local = self._find_local(q)
        if local:
            yield event.plain_result(f"本地有音源：{os.path.basename(local)}，用它学")
            async for r in self._learn_and_send(event, q, {"file": local, "title": q, "autoplay": False}, q + "（本地音源）"):
                yield r
            self._cooling[want] = time.time()
            return
        try:
            sr = await self._post("search", {"q": q}, timeout=40)
        except Exception as e:
            yield event.plain_result(f"搜歌出错了：{e}")
            return
        hits = sr.get("hits") or []
        good = [h for h in hits if h.get("bvid") and similar(q, str(h.get("title") or ""))]
        if not good:
            first = hits[0] if hits else None
            if first:
                yield event.plain_result(f"没搜到《{q}》的靠谱版本，最像的是《{first.get('title') or ''}》。要这首就回「唱 {first.get('title') or q}」")
            else:
                yield event.plain_result(f"没搜到《{q}》，换个名字试试")
            return
        if len(good) == 1:
            async for r in self._learn_hit(event, q, good[0]):
                yield r
            self._cooling[want] = time.time()
            return
        # 多个版本：列候选，等人回数字/歌手/原唱/0
        cand_n = self._cfg_int("candidate_count", 4, 1, 10)
        lst = good[:min(cand_n, len(good))]
        old = self._pending.get(chat)
        self._pending[chat] = {"hits": lst, "query": q, "at": time.time()}
        if old and time.time() - old.get("at", 0) < self._cfg_int("pick_timeout_min", 10, 1, 120) * 60:
            yield event.plain_result(f"（之前《{old.get('query')}》的候选作废了）")
        lines = [f"《{q}》找到 {len(lst)} 个版本，回数字选一个："]
        for k2, h in enumerate(lst):
            lines.append(hit_line(k2, h))
        lines.append("0. 都不学")
        yield event.plain_result("\n".join(lines))
        logger.info(f"[xiaoman_sing] 列出 {len(lst)} 个版本等选择：{q}")

    async def _learn_hit(self, event: AstrMessageEvent, q: str, hit: dict):
        body = {
            "bvid": hit.get("bvid") or "",
            "page": hit.get("page") or 1,
            "title": hit.get("title") or q,
            "artist": hit.get("up") or "",
            "autoplay": False,
        }
        async for r in self._learn_and_send(event, q, body, hit.get("title") or q):
            yield r

    async def _learn_and_send(self, event: AstrMessageEvent, q: str, learn_body: dict, title_hint: str = ""):
        """开始学（带 AstrBot 来源）→ 等学完（SSE/轮询）→ 下载成品 → 按方式发语音条/文件。"""
        learn_body = dict(learn_body)
        try:
            _origin = {
                "via": "astrbot",
                "groupName": str(self._platform(event) or "astrbot")[:80],
                "userId": str(event.get_sender_id() or "")[:24],
                "nick": str(event.get_sender_name() or "")[:80],
            }
            _gid = str(event.get_group_id() or "").strip()
            if _gid:
                _origin["groupId"] = _gid[:24]
            learn_body["origin"] = _origin
            lr = await self._post("learn", learn_body, timeout=60)
        except Exception as e:
            yield event.plain_result(f"学歌请求失败：{e}")
            return
        if not lr.get("ok"):
            if lr.get("error"):
                yield event.plain_result(f"学不了：{lr.get('error')}")
            else:
                yield event.plain_result("学不了，软件没接单。")
            return
        job = lr.get("job") or {}
        jid = job.get("id") or ""
        title = job.get("title") or title_hint or q
        if job.get("state") == "done":
            yield event.plain_result(f"《{title}》已经会了，发给你。")
        else:
            yield event.plain_result(f"好，去学《{title}》了。学完我发出来，大概几分钟。")
        failed, warning = await self._wait_job(jid, 3600)
        if failed:
            yield event.plain_result(f"《{title}》没学成：{failed}")
            return
        if warning:
            yield event.plain_result(f"《{title}》学好了，但要注意：{warning}")
        path = await self._download(jid)
        if not path:
            yield event.plain_result(f"《{title}》学好了，但下载成品失败。")
            return
        dur = float((job or {}).get("durationSec") or 0) or await self._song_duration(jid)
        await self._send_song_file(event, path, title, dur)

    async def _sing_flow(self, event: AstrMessageEvent, query: str):
        """命令入口（/唱 歌名 等）→ 走和自由文本一样的点歌流程。"""
        # 2026-12-28 0.5.4：平台 wake_prefix 为空时（如 WebChat）「唱 轻轻」既命中命令又命中 on_plain 监听；
        # 用事件标记让 on_plain 跳过，命令入口处理完再 stop_event。
        # 注意不能在开头 stop_event：AstrBot 4.30.5 里事件一停，第一条 plain 发出后就不会再拉插件生成器，
        # 后面的「发成品语音/文件」(_push) 就不会执行（实测只出文字不出歌）。
        if event.get_extra("_xiaoman_plain_flow"):
            return
        try:
            event.set_extra("_xiaoman_cmd_flow", True)
        except Exception:
            pass
        async for r in self._ask(event, query):
            yield r
        try:
            event.stop_event()
        except Exception:
            pass
