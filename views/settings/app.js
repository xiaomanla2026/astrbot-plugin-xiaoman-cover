/* 点歌设置页（AstrBot WebUI 视图）：界面和 DSH 的 QQ 点歌插件「点歌设置」是同一套；
   数据读写成 AstrBot 插件自己的配置（group_whitelist / private_whitelist / send_mode / server_url）。 */

const $ = (id) => document.getElementById(id);
const bridge = () => window.AstrBotPluginPage || window.AstrBotPluginView;

let groups = [];
let privIds = [];
let sendAs = 'voice';
let saving = false;

function note(text, bad = false) {
  const el = $('note');
  el.textContent = text || '';
  el.className = bad ? 'qq-note bad' : 'qq-note';
}

function renderTags(hostId, list, onDel, emptyText) {
  const host = $(hostId);
  host.replaceChildren();
  if (!list.length) {
    const e = document.createElement('div');
    e.className = 'qq-empty';
    e.textContent = emptyText;
    host.appendChild(e);
    return;
  }
  const wrap = document.createElement('div');
  wrap.className = 'qq-tags';
  for (const id of list) {
    const tag = document.createElement('span');
    tag.className = 'qq-tag';
    tag.appendChild(document.createTextNode(id));
    const b = document.createElement('button');
    b.type = 'button';
    b.title = '删掉';
    b.textContent = '×';
    b.addEventListener('click', () => {
      onDel(id);
      note('');
      render();
    });
    tag.appendChild(b);
    wrap.appendChild(tag);
  }
  host.appendChild(wrap);
}

function render() {
  renderTags('group-tags', groups, (id) => { groups = groups.filter((x) => x !== id); },
    '还没有群——现在任何群点歌都不会响应。');
  renderTags('priv-tags', privIds, (id) => { privIds = privIds.filter((x) => x !== id); },
    '还没有号——现在谁私聊都不会响应。');
  for (const r of document.querySelectorAll('input[name="send-as"]')) r.checked = r.value === sendAs;
}

function addId(kind) {
  const isGroup = kind === 'group';
  const input = $(isGroup ? 'group-input' : 'priv-input');
  const list = isGroup ? groups : privIds;
  const v = input.value.trim();
  if (!/^\d{5,12}$/.test(v)) {
    note(isGroup ? '群号是一串数字（5–12 位）' : 'QQ 号是一串数字（5–12 位）', true);
    return;
  }
  if (!list.includes(v)) {
    if (isGroup) groups = [...groups, v];
    else privIds = [...privIds, v];
  }
  input.value = '';
  note('');
  render();
}

function apply(d) {
  const s = (d && d.settings) || d || {};
  groups = Array.isArray(s.allowGroups) ? s.allowGroups.map(String) : [];
  privIds = Array.isArray(s.privateIds) ? s.privateIds.map(String) : [];
  if (typeof s.allowPrivate === 'boolean' && !s.allowPrivate) privIds = [];
  sendAs = s.sendAs === 'file' ? 'file' : 'voice';
  $('server-url').value = s.serverUrl || 'http://127.0.0.1:17890';
  render();
}

async function load() {
  const b = bridge();
  if (!b || typeof b.apiGet !== 'function') {
    note('连不上 AstrBot 页面桥接，请重载插件后再打开这一页。', true);
    return;
  }
  try {
    apply(await b.apiGet('settings'));
  } catch (e) {
    note('读取设置失败：' + (e && e.message ? e.message : e), true);
  }
}

async function save() {
  if (saving) return;
  const b = bridge();
  if (!b || typeof b.apiPost !== 'function') {
    note('连不上 AstrBot 页面桥接，请重载插件后再试。', true);
    return;
  }
  saving = true;
  $('save').disabled = true;
  note('');
  try {
    const d = await b.apiPost('settings', {
      allowGroups: groups,
      allowPrivate: privIds.length > 0,
      privateIds: privIds,
      sendAs,
      serverUrl: $('server-url').value.trim(),
    });
    apply(d);
    note('已保存，立刻生效。');
  } catch (e) {
    note('保存失败：' + (e && e.message ? e.message : e), true);
  } finally {
    saving = false;
    $('save').disabled = false;
  }
}

function boot() {
  $('group-add').addEventListener('click', () => addId('group'));
  $('priv-add').addEventListener('click', () => addId('priv'));
  for (const [id, kind] of [['group-input', 'group'], ['priv-input', 'priv']]) {
    $(id).addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        addId(kind);
      }
    });
  }
  for (const r of document.querySelectorAll('input[name="send-as"]')) {
    r.addEventListener('change', () => { if (r.checked) sendAs = r.value; });
  }
  $('save').addEventListener('click', save);
  render();
  load();
}

boot();
