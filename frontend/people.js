/* «Работники»: участки отдельными блоками, карточки работников, выбор нескольких и массовое изменение настроек, имя и фамилия отдельно,
   вкладка «Станки» (справочник и допуск работников). Подключается после data.js: заменяет вкладку «Работники» и раздел «people». */
'use strict';

const PW = { sel: new Set(), q: '', flt: 'all', folded: new Set() };
const wLast = w => (w.last_name || '').toLocaleLowerCase('ru'), wFirst = w => (w.first_name || w.name || '').toLocaleLowerCase('ru');
const wSort = (a, b) => wLast(a).localeCompare(wLast(b), 'ru') || wFirst(a).localeCompare(wFirst(b), 'ru') || a.id - b.id;
const MACH_ST = { available: ['b-done', 'Исправен'], unavailable: ['b-none', 'Не работает'] };
const plural = (n, a, b, c) => { const m = n % 100, k = n % 10; return m > 10 && m < 20 ? c : k === 1 ? a : k > 1 && k < 5 ? b : c; };

/* ---------------- Работники ---------------- */
async function workersTab(box, reload) {
  const foreman = S.me.role === 'foreman';
  const [refs, machines, acc] = await Promise.all([loadRefs(), listAll('/machines'), GET('/machines-access').then(r => r.access)]);
  const workers = (await listAll('/workers')).sort(wSort), centers = refs.centers;
  PW.sel = new Set([...PW.sel].filter(id => workers.some(w => w.id === id)));
  const machOf = id => machines.filter(m => (acc[m.id] || []).includes(id));
  const hint = (foreman ? 'Вы ведёте работников своего участка: добавляете, правите, допускаете к заказам, отмечаете отпуска. Перевести человека на другой участок может руководитель проекта. ' : '')
    + 'Производительность: 1 — норма, 1,2 — на 20% быстрее. Квалификация — допуск к операциям с требуемым уровнем. «Только вручную» — планировщик не даёт работнику заказы сам. Отметьте галочками несколько работников — и измените им настройки сразу.';
  box.innerHTML = `<div class="row" style="margin-bottom:8px"><h2 class="grow" style="margin:0">Работники</h2><button data-add>+ Добавить работника</button></div>
    <p class="hint">${esc(hint)}</p>
    <div class="card pw-tools"><label class="f pw-q"><span>Поиск</span><input type="search" id="pw-q" placeholder="Имя или фамилия" value="${esc(PW.q)}" autocomplete="off"></label>
      <label class="f"><span>Показывать</span><select id="pw-f">${[['all', 'Всех'], ['avail', 'Только доступных'], ['unavail', 'Только недоступных'], ['manual', 'Только вручную (не в автопланировании)'], ['nosec', 'Без участка']].map(([v, l]) => `<option value="${v}" ${PW.flt === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
      <label class="chk pw-all"><input type="checkbox" id="pw-all"> <span>Выбрать всех показанных</span></label></div>
    <div id="pw-bulk" class="pw-bulk" hidden></div><div id="pw-secs"></div>`;
  const match = w => {
    if (PW.q && !`${w.first_name} ${w.last_name} ${w.name}`.toLocaleLowerCase('ru').includes(PW.q.trim().toLocaleLowerCase('ru'))) return false;
    return { all: true, avail: w.status === 'available', unavail: w.status !== 'available', manual: !w.auto_plan, nosec: !w.work_center_id }[PW.flt];
  };
  const shown = () => workers.filter(match);

  function card(w) {
    const ms = machOf(w.id), tg = refs.TGW[w.id];
    return `<div class="pw-card${PW.sel.has(w.id) ? ' on' : ''}${w.status !== 'available' ? ' off' : ''}" data-w="${w.id}">
      <label class="pw-pick" title="Выбрать для массового изменения"><input type="checkbox" data-pick="${w.id}" ${PW.sel.has(w.id) ? 'checked' : ''} aria-label="Выбрать: ${esc(w.name)}"></label>
      <div class="pw-name"><b>${esc(w.name)}</b>${w.is_temporary ? ' <span class="badge b-noop">временный</span>' : ''}</div>
      <div class="pw-badges">${w.status === 'available' ? '<span class="badge b-done">Доступен</span>' : '<span class="badge b-none">Недоступен</span>'}
        ${w.auto_plan ? '<span class="badge b-work">автопланирование</span>' : '<span class="badge b-risk">только вручную</span>'}${tg ? '<span class="ok" title="Telegram привязан">✔ Telegram</span>' : ''}</div>
      <dl class="pw-dl"><dt>Квалификация</dt><dd>${esc(qn(refs.quals, w.skill))}</dd><dt>Производительность</dt><dd>${num(w.perf)}</dd>
        ${machines.length ? `<dt>Станки</dt><dd>${ms.length ? esc(ms.map(m => m.name).join(', ')) : '<span class="muted">—</span>'}</dd>` : ''}</dl>
      <div class="pw-acts"><button class="small" data-wc="${w.id}">Карточка</button><button class="small secondary" data-e="${w.id}">Изменить</button><button class="small secondary" data-ac="${w.id}">Допуски</button>
        <button class="small secondary" data-ab="${w.id}">Отпуска</button><button class="small secondary" data-tg="${w.id}">Telegram</button><button class="small danger" data-d="${w.id}" aria-label="Удалить ${esc(w.name)}">Удалить</button></div></div>`;
  }

  function sections() {
    const vis = shown(), by = new Map();
    for (const w of vis) { const k = w.work_center_id || 0; if (!by.has(k)) by.set(k, []); by.get(k).push(w); }
    const order = [...centers.map(c => c.id), 0].filter(k => by.has(k) || (!foreman && k && !PW.q && PW.flt === 'all'));
    if (!workers.length) return '<div class="card empty">Работников пока нет. Нажмите «Добавить работника».</div>';
    if (!vis.length) return '<div class="card empty">Никто не подходит под условия поиска.</div>';
    return order.map(k => {
      const list = by.get(k) || [], name = k ? (refs.C[k]?.name || 'Участок') : 'Без участка', all = workers.filter(w => (w.work_center_id || 0) === k);
      const ids = list.map(w => w.id), on = ids.length && ids.every(i => PW.sel.has(i)), part = !on && ids.some(i => PW.sel.has(i)), fold = PW.folded.has(k);
      return `<section class="card pw-sec" data-sec="${k}"><header class="pw-sh"><label class="pw-pick" title="Выбрать всех на участке"><input type="checkbox" data-secpick="${k}" ${on ? 'checked' : ''} ${ids.length ? '' : 'disabled'} aria-label="Выбрать всех: ${esc(name)}"></label>
        <h3 class="grow">${esc(name)}</h3><span class="muted pw-cnt">${all.length} ${plural(all.length, 'работник', 'работника', 'работников')} · доступны ${all.filter(w => w.status === 'available').length}${all.some(w => !w.auto_plan) ? ' · вручную ' + all.filter(w => !w.auto_plan).length : ''}</span>
        <button class="small secondary" data-fold="${k}" aria-expanded="${!fold}">${fold ? 'Показать' : 'Свернуть'}</button></header>
        ${fold ? '' : list.length ? `<div class="pw-grid">${list.map(card).join('')}</div>` : '<p class="muted pw-none">На этом участке пока нет работников.</p>'}</section>`.replace('<input type="checkbox" data-secpick', part ? '<input type="checkbox" data-part="1" data-secpick' : '<input type="checkbox" data-secpick');
    }).join('');
  }

  function bulkBar() {
    const n = PW.sel.size, el = $('#pw-bulk', box);
    el.hidden = !n;
    if (!n) return;
    el.innerHTML = `<b>Выбрано: ${n}</b><span class="muted">Изменить сразу всем выбранным:</span>
      <button class="small" data-bk="auto1">Включить автопланирование</button><button class="small secondary" data-bk="auto0">Выключить автопланирование</button>
      <button class="small secondary" data-bk="more">Другие настройки…</button><button class="small secondary" data-bk="clear">Снять выбор</button>`;
    $$('[data-bk]', el).forEach(b => b.onclick = () => ({
      auto1: () => bulk({ auto_plan: true }, 'Автопланирование включено'), auto0: () => bulk({ auto_plan: false }, 'Автопланирование выключено'),
      more: () => bulkForm(), clear: () => { PW.sel.clear(); paint(); },
    })[b.dataset.bk]());
  }

  async function bulk(changes, okText) {
    try {
      const r = await POST('/workers/bulk', { ids: [...PW.sel], changes });
      toast(`${okText || 'Сохранено'}: изменено ${r.updated} из ${r.selected}${r.replan_needed ? '. Чтобы план это учёл, перепланируйте участки' : ''}`);
      reload();
    } catch (e) { toast(errText(e), true); }
  }

  function bulkForm() {
    const rows = [
      { k: 'auto_plan', label: 'Участие в автопланировании', html: '<select data-v><option value="1">Участвует</option><option value="0">Только вручную</option></select>', get: v => v === '1' },
      { k: 'status', label: 'Статус', html: '<select data-v><option value="available">Доступен</option><option value="unavailable">Недоступен</option></select>', get: v => v },
      { k: 'skill', label: 'Квалификация', html: `<select data-v>${qOpts(refs.quals).map(o => `<option value="${o.v}">${esc(o.l)}</option>`).join('')}</select>`, get: v => +v },
      { k: 'perf', label: 'Производительность', html: '<input data-v type="number" min="0.1" max="10" step="0.05" value="1">', get: v => +v },
      ...(foreman ? [] : [{ k: 'work_center_id', label: 'Участок', html: `<select data-v><option value="">— без участка —</option>${centers.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}</select>`, get: v => v === '' ? null : +v }]),
    ];
    const m = modal(`<h2>Изменить настройки: выбрано ${PW.sel.size}</h2><p class="hint">Отметьте только то, что нужно изменить, — остальные настройки работников не тронутся.</p><form novalidate>
      ${rows.map(r => `<div class="pw-brow"><label class="chk"><input type="checkbox" data-use="${r.k}"> <span>${esc(r.label)}</span></label><div class="pw-bval" data-val="${r.k}">${r.html}</div></div>`).join('')}
      <div class="err" data-err role="alert"></div><div class="row"><button type="submit">Применить</button><button type="button" class="secondary" data-x>Отмена</button></div></form>`);
    $('[data-x]', m.el).onclick = m.close;
    $$('[data-val] [data-v]', m.el).forEach(i => i.oninput = i.onchange = () => { const c = $(`[data-use="${i.closest('[data-val]').dataset.val}"]`, m.el); c.checked = true; });
    $('form', m.el).onsubmit = async e => {
      e.preventDefault(); const er = $('[data-err]', m.el), changes = {};
      for (const r of rows) if ($(`[data-use="${r.k}"]`, m.el).checked) changes[r.k] = r.get($('[data-v]', $(`[data-val="${r.k}"]`, m.el)).value);
      if (!Object.keys(changes).length) { er.textContent = 'Отметьте, что изменить'; return; }
      if ('perf' in changes && !(changes.perf > 0)) { er.textContent = 'Производительность должна быть больше нуля'; return; }
      try { m.close(); await bulk(changes); } catch (x) { er.textContent = errText(x); }
    };
  }

  function paint() {
    $('#pw-secs', box).innerHTML = sections(); bulkBar();
    const vis = shown(), all = $('#pw-all', box); all.checked = vis.length > 0 && vis.every(w => PW.sel.has(w.id)); all.indeterminate = !all.checked && vis.some(w => PW.sel.has(w.id));
    $$('[data-part]', box).forEach(i => i.indeterminate = true);
    $$('[data-pick]', box).forEach(i => i.onchange = () => { const id = +i.dataset.pick; i.checked ? PW.sel.add(id) : PW.sel.delete(id); paint(); });
    $$('[data-secpick]', box).forEach(i => i.onchange = () => { const k = +i.dataset.secpick; for (const w of shown().filter(w => (w.work_center_id || 0) === k)) i.checked ? PW.sel.add(w.id) : PW.sel.delete(w.id); paint(); });
    $$('[data-fold]', box).forEach(b => b.onclick = () => { const k = +b.dataset.fold; PW.folded.has(k) ? PW.folded.delete(k) : PW.folded.add(k); paint(); });
    $$('[data-wc]', box).forEach(b => b.onclick = () => openWorkerCard(refs.W[b.dataset.wc]));
    $$('[data-tg]', box).forEach(b => b.onclick = () => openTelegram('worker', +b.dataset.tg, refs.W[b.dataset.tg].name, reload));
    $$('[data-ac]', box).forEach(b => b.onclick = () => openAccess(refs.W[b.dataset.ac], refs));
    $$('[data-ab]', box).forEach(b => b.onclick = () => openAbsences(refs.W[b.dataset.ab]));
    $$('[data-e]', box).forEach(b => b.onclick = () => workerForm(workers.find(w => w.id == b.dataset.e), refs, machines, acc, reload));
    $$('[data-d]', box).forEach(b => b.onclick = async () => {
      if (!await confirmBox('Удалить работника?')) return;
      try { await DEL(`/workers/${b.dataset.d}`); PW.sel.delete(+b.dataset.d); toast('Удалено'); reload(); } catch (e) { toast(errText(e), true); }
    });
  }
  $('#pw-q', box).oninput = e => { PW.q = e.target.value; paint(); };
  $('#pw-f', box).onchange = e => { PW.flt = e.target.value; paint(); };
  $('#pw-all', box).onchange = e => { for (const w of shown()) e.target.checked ? PW.sel.add(w.id) : PW.sel.delete(w.id); paint(); };
  $('[data-add]', box).onclick = () => workerForm(null, refs, machines, acc, reload);
  paint();
}

/* форма работника: имя и фамилия раздельно, настройки, допуск к станкам */
function workerForm(row, refs, machines, acc, reload) {
  const foreman = S.me.role === 'foreman';
  const fields = [{ name: 'first_name', label: 'Имя', required: true }, { name: 'last_name', label: 'Фамилия', required: !row || !!row.last_name },
    ...(foreman ? [] : [{ name: 'work_center_id', label: 'Участок', type: 'select', options: opts(refs.centers), num: true }]),
    { name: 'perf', label: 'Производительность', type: 'number', required: true, min: 0.1, max: 10, step: 0.05 },
    { name: 'skill', label: 'Квалификация', type: 'select', options: qOpts(refs.quals), required: true, num: true, help: 'Уровни настраиваются в «Организация → Об организации»' },
    { name: 'status', label: 'Статус', type: 'select', required: true, options: [{ v: 'available', l: 'Доступен' }, { v: 'unavailable', l: 'Недоступен' }] },
    { name: 'auto_plan', label: 'Участвует в автопланировании', type: 'checkbox', help: 'Выключено — планировщик не даёт работнику заказы сам; задания ему ставят вручную в «Выполнение → План на день». Так добавляются временные работники.' }];
  const have = row ? machines.filter(m => (acc[m.id] || []).includes(row.id)).map(m => m.id) : [];
  const extra = machines.length ? `<fieldset style="border:1px solid var(--line);border-radius:6px;margin-bottom:10px"><legend class="muted">Допущен к станкам</legend><div class="row" style="flex-wrap:wrap">${machines.map(m => `<label class="chip"><input type="checkbox" name="mach" value="${m.id}" ${have.includes(m.id) ? 'checked' : ''}><span>${esc(m.name)}${m.work_center_id && refs.C[m.work_center_id] ? ' · ' + esc(refs.C[m.work_center_id].name) : ''}</span></label>`).join('')}</div></fieldset>` : '';
  formModal({
    title: row ? 'Изменить работника' : 'Добавить работника', fields, extra, values: row || { perf: 1, skill: 1, status: 'available', auto_plan: true },
    onSubmit: async (vals, m) => {
      const saved = row ? await PATCH(`/workers/${row.id}`, { ...vals, version: row.version }) : await POST('/workers', vals);
      if (machines.length) {
        const now = $$('[name=mach]:checked', m.el).map(i => +i.value);
        for (const mc of machines) {
          const was = (acc[mc.id] || []).includes(saved.id), is = now.includes(mc.id);
          if (was !== is) await PUT(`/machines/${mc.id}/workers`, { worker_ids: is ? [...(acc[mc.id] || []), saved.id] : (acc[mc.id] || []).filter(x => x !== saved.id) });
        }
      }
      m.close(); toast('Сохранено'); reload();
    },
  });
}

/* ---------------- Станки ---------------- */
async function machinesTab(box, reload) {
  const foreman = S.me.role === 'foreman';
  const [centers, machines, acc, workers] = await Promise.all([listAll('/work-centers'), listAll('/machines'), GET('/machines-access').then(r => r.access), listAll('/workers')]);
  const C = Object.fromEntries(centers.map(c => [c.id, c])), W = Object.fromEntries(workers.map(w => [w.id, w]));
  const by = new Map();
  for (const m of machines) { const k = m.work_center_id || 0; if (!by.has(k)) by.set(k, []); by.get(k).push(m); }
  const order = [...centers.map(c => c.id), 0].filter(k => by.has(k) || (!foreman && k));
  const mcard = m => {
    const ws = (acc[m.id] || []).map(i => W[i]).filter(Boolean).sort(wSort), st = MACH_ST[m.status] || MACH_ST.available;
    return `<div class="pw-card${m.status !== 'available' ? ' off' : ''}"><div class="pw-name"><b>${esc(m.name)}</b></div><div class="pw-badges"><span class="badge ${st[0]}">${st[1]}</span></div>
      ${m.note ? `<p class="muted pw-note">${esc(m.note)}</p>` : ''}
      <div class="pw-ops"><span class="muted">Допущены:</span> ${ws.length ? ws.map(w => `<span class="chip pw-chip">${esc(w.name)}</span>`).join('') : '<span class="muted">никто не указан</span>'}</div>
      <div class="pw-acts"><button class="small" data-ma="${m.id}">Допуск работников</button><button class="small secondary" data-me="${m.id}">Изменить</button><button class="small danger" data-md="${m.id}" aria-label="Удалить ${esc(m.name)}">Удалить</button></div></div>`;
  };
  box.innerHTML = `<div class="row" style="margin-bottom:8px"><h2 class="grow" style="margin:0">Станки</h2><button data-add>+ Добавить станок</button></div>
    <p class="hint">Справочник оборудования по участкам: название, состояние и кто допущен к работе на станке. Допуск можно задать здесь или в карточке работника. Планировщик станки пока не учитывает.</p>
    ${machines.length || !foreman ? order.map(k => `<section class="card pw-sec"><header class="pw-sh"><h3 class="grow">${esc(k ? (C[k]?.name || 'Участок') : 'Без участка')}</h3><span class="muted pw-cnt">станков: ${(by.get(k) || []).length}</span></header>
      ${(by.get(k) || []).length ? `<div class="pw-grid">${by.get(k).map(mcard).join('')}</div>` : '<p class="muted pw-none">На этом участке станков пока нет.</p>'}</section>`).join('') : ''}
    ${!machines.length ? '<div class="card empty">Станков пока нет. Нажмите «Добавить станок».</div>' : ''}`;
  const form = row => formModal({
    title: row ? 'Изменить станок' : 'Добавить станок', values: row || { status: 'available' },
    fields: [{ name: 'name', label: 'Название', required: true, help: 'Например: «Форматно-раскроечный», «Кромочный»' },
      ...(foreman ? [] : [{ name: 'work_center_id', label: 'Участок', type: 'select', options: opts(centers), num: true }]),
      { name: 'status', label: 'Состояние', type: 'select', required: true, options: [{ v: 'available', l: 'Исправен' }, { v: 'unavailable', l: 'Не работает (ремонт, простой)' }] },
      { name: 'note', label: 'Примечание', help: 'Модель, инв. номер и т. п.' }],
    onSubmit: async (vals, m) => { if (row) await PATCH(`/machines/${row.id}`, { ...vals, version: row.version }); else await POST('/machines', vals); m.close(); toast('Сохранено'); reload(); },
  });
  const access = m => {
    const cur = new Set(acc[m.id] || []), list = workers.filter(w => !foreman || w.work_center_id === S.me.work_center_id).sort(wSort);
    const mm = modal(`<h2>Допуск к станку «${esc(m.name)}»</h2><p class="hint">Отметьте работников, которые могут работать на этом станке.</p><form novalidate>
      <div class="pw-acclist">${list.length ? list.map(w => `<label class="chk"><input type="checkbox" value="${w.id}" ${cur.has(w.id) ? 'checked' : ''}> <span>${esc(w.name)}${w.work_center_id && C[w.work_center_id] ? `<span class="muted"> · ${esc(C[w.work_center_id].name)}</span>` : ''}</span></label>`).join('') : '<p class="muted">Нет работников.</p>'}</div>
      <div class="err" data-err role="alert"></div><div class="row"><button type="submit">Сохранить</button><button type="button" class="secondary" data-x>Отмена</button></div></form>`);
    $('[data-x]', mm.el).onclick = mm.close;
    $('form', mm.el).onsubmit = async e => { e.preventDefault(); try { await PUT(`/machines/${m.id}/workers`, { worker_ids: $$('input:checked', mm.el).map(i => +i.value) }); mm.close(); toast('Допуск сохранён'); reload(); } catch (x) { $('[data-err]', mm.el).textContent = errText(x); } };
  };
  $('[data-add]', box).onclick = () => form(null);
  $$('[data-me]', box).forEach(b => b.onclick = () => form(machines.find(m => m.id == b.dataset.me)));
  $$('[data-ma]', box).forEach(b => b.onclick = () => access(machines.find(m => m.id == b.dataset.ma)));
  $$('[data-md]', box).forEach(b => b.onclick = async () => { if (!await confirmBox('Удалить станок?')) return; try { await DEL(`/machines/${b.dataset.md}`); toast('Удалено'); reload(); } catch (e) { toast(errText(e), true); } });
}

TABS.workers = { label: 'Работники', custom: workersTab };
TABS.machines = { label: 'Станки', custom: machinesTab };
SCREENS.people = (v, tab) => tabsScreen(v, {
  title: S.me.role === 'foreman' ? 'Работники участка' : 'Работники',
  tabs: S.me.role === 'foreman' ? { workers: TABS.workers, machines: TABS.machines } : { centers: TABS.centers, workers: TABS.workers, machines: TABS.machines, reasons: TABS.reasons },
  tab, key: 'peopleTab', self: SCREENS.people, def: 'workers',
});
