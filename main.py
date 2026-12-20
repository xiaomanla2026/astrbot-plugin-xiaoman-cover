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
import os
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
COMMANDS = ("唱", "点歌", "来一首", "翻唱")
BASE = "/api/dsh-xiaoman-cover"


def _chain(*components):
    if MessageChain is None:
        return None
    return MessageChain(list(components))


@register(PLUGIN_NAME, "小满", "小满的歌点歌：调桌面软件学歌，成品发回群", "0.4.4")
class XiaomanSing(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}

    # ---------- 配置 ----------
    def _cfg(self, key, default=None):
        v = self.config.get(key, default)
        return v if v is not None else default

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
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body or {}, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                return await r.json(content_type=None)

    async def _online(self) -> bool:
        try:
            d = await self._get("studio", timeout=3)
            return bool(d.get("ok"))
        except Exception:
            return False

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
                    proc = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-y", "-i", raw, "-b:a", "320k", "-f", "mp3", mp3p)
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
    async def _wait_job(self, jid: str, deadline_sec: float = 3600) -> str | None:
        """等一首歌学完：轮询 /jobs（每 4 秒）。返回失败原因，成功返回 None。"""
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
                return job.get("reason") or "学歌失败"
            if job.get("state") == "done":
                return None
        return "学习超时"

    async def _sing_flow(self, event: AstrMessageEvent, query: str):
        query = (query or "").strip()
        if not query:
            yield event.plain_result("要点什么歌？比如「唱 晴天」。")
            return
        if not self._allowed(event):
            yield event.plain_result("这个群不在点歌白名单里。")
            return
        try:
            st = await self._get("studio", timeout=5)
        except Exception:
            yield event.plain_result("小满的歌软件没开着。先打开它（桌面「小满的歌」）。没装的话到这里下载：https://github.com/xiaomanla2026/xiaoman-sing-app/releases/latest")
            return
        if not st.get("ok"):
            yield event.plain_result(f"软件回了个错误：{st.get('error') or '未知'}")
            return
        if not st.get("ready"):
            needs = st.get("needs") or []
            lines = [f"· {x.get('name')}（{round((x.get('bytes') or 0) / 1e9, 1)} GB）" for x in needs]
            yield event.plain_result("软件开着，但学歌环境还没准备好：\n" + "\n".join(lines)
                                     + "\n在软件里打开「更多 → 设置（学歌配置）」点「一键准备」（可选推荐/快速/轻量三档）。")
            return

        # 1) 搜歌
        try:
            sr = await self._post("search", {"q": query}, timeout=40)
        except Exception as e:
            yield event.plain_result(f"搜歌失败：{e}")
            return
        hits = sr.get("hits") or []
        if not hits:
            yield event.plain_result(f"没搜到「{query}」。")
            return
        hit = hits[0]
        bvid = hit.get("bvid") or ""
        if not bvid:
            yield event.plain_result(f"搜到的「{hit.get('title')}」没有 BV 号，换个说法试试。")
            return

        # 2) 开始学
        try:
            lr = await self._post("learn", {
                "bvid": bvid, "page": hit.get("page") or 1,
                "title": hit.get("title") or query,
                "artist": hit.get("up") or "",
                "autoplay": False,
            }, timeout=60)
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
        title = job.get("title") or hit.get("title") or query
        if job.get("state") == "done":
            yield event.plain_result(f"《{title}》已经会了，发给你。")
        else:
            yield event.plain_result(f"好，去学《{title}》了。学完我发出来，大概几分钟。")

        # 3) 等它学完（SSE 推送优先，连不上就退回轮询）
        failed = await self._wait_job(jid, 3600)
        if failed:
            yield event.plain_result(f"《{title}》没学成：{failed}")
            return

        # 4) 下载并发送
        path = await self._download(jid)
        if not path:
            yield event.plain_result(f"《{title}》学好了，但下载成品失败。")
            return
        dur = float((job or {}).get("durationSec") or 0) or await self._song_duration(jid)
        ext = os.path.splitext(path)[1].lstrip(".") or "mp3"
        if self.send_voice and dur and dur <= 600 and ext == "mp3":
            await self._push(event, Record(file=path))
        else:
            await self._push(event, File(name=f"{title}.{ext}", file=path))
