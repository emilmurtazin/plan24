/* «Узлы» на карте потока. Узел — именованная группа операций версии маршрута с количеством каждой операции на один узел
   (например, «Каркас»: раскрой ×4, кромление ×4, сверление ×2). Факт по узлу («сделано K узлов») отмечает выполненными все его операции
   на нужное количество; если по операции уже выполнено больше — её факт не меняется (логика на сервере, nodes_service.py).
   Здесь — вспомогательные функции; доска, выбор и перерисовка живут в flow.js. */

const fnToday = M => M.today || new Date().toISOString().slice(0, 10);
const fnItemsBody = g => g.items.map(i => ({ operation_id: i.operation_id, qty: i.qty }));

/* положение узлов на доске: сохранённое или под операциями в ряд */
function fnPlace(M, P, W, H) {
  const PG = {}, bottom = Math.max(0, ...M.nodes.map(n => (P[n.id] ? P[n.id].y + H : 0)));
  (M.groups || []).forEach((g, i) => { PG[g.id] = g.x != null && g.y != null ? { x: g.x, y: g.y } : { x: 20 + i * (W + 30), y: (bottom || 20) + 70 }; });
  return PG;
}

/* связи выбранного узла с его операциями (штриховые линии снизу вверх) и подписи «×количество» */
function fnDrawLinks(svg, M, P, PG, pick, W, H) {
  if (!pick || pick.type !== 'group') return;
  const g = (M.groups || []).find(x => x.id === pick.id), a = g && PG[g.id]; if (!a) return;
  const NS = 'http://www.w3.org/2000/svg', mk = (n, at) => { const e = document.createElementNS(NS, n); for (const k in at) e.setAttribute(k, at[k]); return e; };
  for (const it of g.items) {
    const b = P[it.operation_id]; if (!b) continue;
    const x1 = a.x + W / 2, y1 = a.y, x2 = b.x + W / 2, y2 = b.y + H, d = Math.max(40, Math.abs(y1 - y2) / 2);
    svg.appendChild(mk('path', { d: `M${x1},${y1} C${x1},${y1 - d} ${x2},${y2 + d} ${x2},${y2}`, class: 'fm-glink' }));
  }
}

/* карточка узла на доске */
function fnCardHtml(g, M) {
  const line = M.line, pct = line ? g.pct : 0;
  const sub = line ? `${num(g.done)} из ${num(g.required)} узл. · ${num(g.pct)}%` : `${g.items.length} ${g.items.length === 1 ? 'операция' : 'операций'}${g.per_item !== 1 ? ' · ' + num(g.per_item) + ' на изделие' : ''}`;
  const names = g.items.slice(0, 3).map(i => `${esc(i.name)} ×${num(i.qty)}`).join(', ') + (g.items.length > 3 ? '…' : '');
  return `${line ? `<div class="fm-fill" style="width:${pct}%;--p:${pct}%"></div>` : ''}<div class="fm-body"><div class="fn-kind">УЗЕЛ</div><div class="fm-name" title="${esc(g.name)}">${esc(g.name)}</div><div class="fm-meta">${sub}</div><div class="fm-sec" title="${esc(names)}">${names || 'нет операций'}</div></div>${line && g.pct >= 99.95 ? '<span class="fm-ok" aria-label="выполнен">✔</span>' : ''}`;
}

/* строка-сводка по узлам заказа над доской */
function fnChips(M) {
  const gs = M.groups || []; if (!gs.length) return '';
  return `<div class="fn-chips" role="group" aria-label="Узлы">${gs.map(g => `<button type="button" class="chip fn-chip ${M.line ? (g.pct >= 99.95 ? 'done' : g.done_raw > 0 ? 'part' : '') : ''}" data-g="${g.id}"><b>${esc(g.name)}</b>${M.line ? ` <span>${num(g.done)}/${num(g.required)}</span>` : ` <span>${g.items.length} опер.</span>`}</button>`).join('')}</div>`;
}

/* в панели операции: в какие узлы она входит */
function fnOpGroups(M, n) {
  const gs = (M.groups || []).filter(g => g.items.some(i => i.operation_id === n.id)); if (!gs.length) return '';
  return `<h4>Входит в узлы</h4><div class="row" style="gap:6px;flex-wrap:wrap">${gs.map(g => `<button type="button" class="chip fn-chip" data-g="${g.id}">${esc(g.name)} ×${num(g.items.find(i => i.operation_id === n.id).qty)}</button>`).join('')}</div>`;
}

/* панель выбранного узла */
function fnPanel(M, g, can, lastRes) {
  const line = M.line, free = M.nodes.filter(n => !g.items.some(i => i.operation_id === n.id));
  const items = g.items.map(i => {
    const over = line && i.need_total > i.op_required + 1e-9;
    return `<li class="fn-it"><div class="fn-n"><b>${esc(i.name)}</b>${can ? `<button type="button" class="small danger fn-x" data-rm="${i.operation_id}" aria-label="Убрать операцию из узла" title="Убрать из узла">✕</button>` : ''}</div>
      <div class="fn-m">на узел: ${can ? `<input type="number" class="fn-q" min="0.001" step="any" data-q="${i.operation_id}" value="${i.qty}" aria-label="Количество на узел">` : `<b>${num(i.qty)}</b>`} ${esc(i.unit)}</div>
      ${line ? `<div class="fn-m muted">нужно всего ${num(i.need_total)} · по операции сделано <b>${num(i.op_done)}</b> из ${num(i.op_required)}${over ? ' <span class="err" title="Узлами нужно больше, чем требует операция: отметится не больше потребности операции">⚠ больше потребности</span>' : ''}</div>` : ''}</li>`;
  }).join('');
  return `<h3>Узел «${esc(g.name)}»</h3>
    ${line ? `<div class="fm-total"><div class="bar"><i style="width:${g.pct}%"></i></div><b>${num(g.done)}</b> из ${num(g.required)} узлов (${num(g.pct)}%)</div>` : '<p class="muted fm-note">Выберите позицию заказа, чтобы видеть выполнение и вносить факт по узлу.</p>'}
    ${can ? `<label class="f">Название<input id="fn-name" maxlength="120" value="${esc(g.name)}"></label>` : ''}
    <label class="f">Узлов на одно изделие${can ? `<input type="number" id="fn-per" min="0.001" step="any" value="${g.per_item}">` : `: <b>${num(g.per_item)}</b>`}</label>
    <h4>Состав узла</h4>${g.items.length ? `<ul class="fn-list">${items}</ul>` : '<p class="muted">В узле пока нет операций.</p>'}
    ${can && free.length ? `<div class="fn-add"><select id="fn-addop" aria-label="Операция для добавления"><option value="">+ Операция…</option>${free.map(n => `<option value="${n.id}">${esc(n.name)}</option>`).join('')}</select><input type="number" id="fn-addq" min="0.001" step="any" value="1" aria-label="Количество на узел"></div>` : ''}
    ${line && M.can_fact ? `<h4>Внести факт по узлу</h4>
      <p class="muted fm-note">Сколько узлов сделано за день. Операции узла отметятся выполненными на нужное количество (узлов × количество в узле). Если по операции уже сделано больше — её факт не меняется.</p>
      <label class="f">Дата<input type="date" id="fn-fd" value="${fnToday(M)}" max="${fnToday(M)}"></label>
      <label class="f">Сделано узлов за день<input type="number" id="fn-fq" min="0" step="any" inputmode="decimal" placeholder="осталось ${num(Math.max(g.required - g.done_raw, 0))}"></label>
      <label class="f">Комментарий<input id="fn-fn" maxlength="400" placeholder="нужен, если узлов больше, чем по заказу"></label>
      <button class="small" id="fn-fact" ${g.items.length ? '' : 'disabled'}>Внести факт по узлу</button>
      ${lastRes || ''}
      ${(g.facts || []).length ? `<h4>Внесено по узлу</h4><ul class="fm-preds">${g.facts.map(f => `<li><span>${fmtDY(f.date)} — <b>${num(f.qty)}</b> узл.${f.note ? `<span class="muted fm-pp"> · ${esc(f.note)}</span>` : ''}</span><button type="button" class="small danger" data-cancel="${f.id}" aria-label="Отменить факт" title="Отменить: снимется только то, что узел добавил в операции">✕</button></li>`).join('')}</ul>` : ''}` : ''}
    ${can ? '<div class="row" style="margin-top:12px"><button type="button" class="small danger" id="fn-del">Удалить узел</button></div>' : ''}`;
}

/* ctx: { reload(), result(html), drop() } */
function fnWire(side, M, g, can, ctx) {
  const run = async (fn, btn) => { if (btn) btn.disabled = true; try { await fn(); } catch (e) { toast(errText(e), true); } finally { if (btn) btn.disabled = false; } };
  const patch = body => run(async () => { await PATCH(`/nodes/${g.id}`, body); await ctx.reload(); });
  const nm = $('#fn-name', side); if (nm) nm.onchange = () => { const v = nm.value.trim(); if (!v) { nm.value = g.name; return toast('Укажите название узла', true); } if (v !== g.name) patch({ name: v }); };
  const pi = $('#fn-per', side); if (pi) pi.onchange = () => { if (!(+pi.value > 0)) { pi.value = g.per_item; return toast('Должно быть больше нуля', true); } patch({ per_item: +pi.value }); };
  $$('[data-q]', side).forEach(i => i.onchange = () => { if (!(+i.value > 0)) { toast('Количество должно быть больше нуля', true); return ctx.reload(); } patch({ items: fnItemsBody(g).map(x => x.operation_id === +i.dataset.q ? { ...x, qty: +i.value } : x) }); });
  $$('[data-rm]', side).forEach(b => b.onclick = () => patch({ items: fnItemsBody(g).filter(x => x.operation_id !== +b.dataset.rm) }));
  const ad = $('#fn-addop', side); if (ad) ad.onchange = () => { if (!ad.value) return; const q = +$('#fn-addq', side).value; if (!(q > 0)) return toast('Количество должно быть больше нуля', true); patch({ items: [...fnItemsBody(g), { operation_id: +ad.value, qty: q }] }); };
  const f = $('#fn-fact', side);
  if (f) f.onclick = () => run(async () => {
    const qty = $('#fn-fq', side).value.trim(), date = $('#fn-fd', side).value;
    if (qty === '' || isNaN(+qty) || +qty < 0) return toast('Введите, сколько узлов сделано', true);
    if (!date || date > fnToday(M)) return toast('Выберите сегодняшнюю или прошедшую дату', true);
    const r = await POST(`/nodes/${g.id}/fact`, { order_line_id: M.line.id, fact_date: date, qty: +qty, note: $('#fn-fn', side).value.trim() });
    const li = r.operations.map(o => `<li><b>${esc(o.name)}</b>: ${o.added > 0 ? `отмечено +${num(o.added)} ${esc(o.unit)}` : 'без изменений (уже выполнено ' + num(o.done) + ')'}${o.capped ? ' · ограничено потребностью операции' : ''}</li>`).join('');
    ctx.result(`<div class="banner fn-res" role="status"><div><b>${r.replaced ? `Факт за ${fmtDY(date)} заменён (было ${num(r.previous_qty)})` : 'Факт по узлу внесён'}</b><ul>${li}</ul></div></div>`);
    await ctx.reload();
  }, f);
  $$('[data-cancel]', side).forEach(b => b.onclick = () => { if (!confirm('Отменить факт по узлу? Из операций снимется только то, что добавил этот факт.')) return; run(async () => { const r = await DEL(`/nodes/facts/${b.dataset.cancel}`); ctx.result(''); toast(`Факт отменён, операций скорректировано: ${r.reverted_operations}`); await ctx.reload(); }, b); });
  const dl = $('#fn-del', side); if (dl) dl.onclick = () => { if (!confirm(`Удалить узел «${g.name}»? Операции маршрута останутся.`)) return; run(async () => { await DEL(`/nodes/${g.id}`); ctx.drop(); await ctx.reload(); toast('Узел удалён'); }, dl); };
}

/* окно «+ Узел» */
function fnAddModal(M, done) {
  const m = modal(`<h2>Новый узел</h2><p class="hint">Узел — группа операций этой версии маршрута с количеством каждой на один узел. Факт по узлу сразу отметит выполненными все его операции.</p><form novalidate>
    <label class="f">Название *<input name="name" maxlength="120" required placeholder="Например, Каркас"></label>
    <label class="f">Узлов на одно изделие<input type="number" name="per" min="0.001" step="any" value="1"></label>
    <fieldset style="border:1px solid var(--line);border-radius:6px;margin-bottom:10px"><legend class="muted">Операции узла и количество на один узел</legend>
      ${M.nodes.length ? M.nodes.map(n => `<div class="fn-pick"><label class="chk"><input type="checkbox" name="op" value="${n.id}"><span>${esc(n.name)}</span></label><input type="number" class="fn-q" data-pq="${n.id}" min="0.001" step="any" value="1" aria-label="Количество ${esc(n.name)} на узел"> <span class="muted">${esc(n.unit)}</span></div>`).join('') : '<span class="muted">В маршруте пока нет операций.</span>'}</fieldset>
    <p class="muted fm-note">Состав можно изменить позже или загрузить файлом («Узлы из файла»).</p>
    <div class="err" data-err role="alert"></div><div class="row"><button type="submit">Создать</button><button type="button" class="secondary" data-x>Отмена</button></div></form>`);
  const form = $('form', m.el); $('[data-x]', m.el).onclick = m.close;
  form.onsubmit = async e => {
    e.preventDefault(); const er = $('[data-err]', m.el); er.textContent = ''; const btn = $('button[type=submit]', m.el); btn.disabled = true;
    try {
      const items = $$('[name=op]:checked', form).map(c => ({ operation_id: +c.value, qty: +$(`[data-pq="${c.value}"]`, form).value }));
      if (items.some(i => !(i.qty > 0))) throw new Error('Количество операции в узле должно быть больше нуля');
      const r = await POST('/nodes', { routing_id: M.routing.id, name: form.elements.name.value.trim(), per_item: +form.elements.per.value || 1, items });
      m.close(); toast('Узел создан'); done(r.id);
    } catch (x) { er.textContent = errText(x); btn.disabled = false; }
  };
}

/* загрузка состава узлов из файла (CSV/TSV) — общий механизм importModal */
function fnImport(M, done) {
  importModal({
    title: 'Загрузить узлы из файла',
    hint: 'По строке на операцию узла. Столбцы: <b>Узел, Операция, Количество</b> (на один узел); необязательно — <b>Узлов на изделие</b>. Названия операций должны совпадать с операциями открытой версии маршрута. Узел из файла получает состав целиком по файлу, нового узла с таким названием ещё нет — создаётся.',
    spec: { node: ['узел', 'названиеузла', 'узлы'], operation: ['операция'], qty: ['количество', 'колво', 'количествонаузел', 'нанузел'], per_item: ['узловнаизделие', 'наизделие', 'узлов'] },
    required: ['node', 'operation', 'qty'],
    labels: { node: 'Узел', operation: 'Операция', qty: 'Количество' },
    template: { name: 'узлы-шаблон.csv', lines: [['Узел', 'Операция', 'Количество', 'Узлов на изделие'], ...(M.nodes.length >= 2 ? [['Каркас', M.nodes[0].name, '4', '1'], ['Каркас', M.nodes[1].name, '2', ''], ['Дверь', M.nodes[0].name, '1', '2']] : [['Каркас', 'Операция', '4', '1']])] },
    path: '/nodes/import',
    readOptions: () => ({ routing_id: M.routing.id }),
    summary: (r, dry) => `${dry ? 'Файл в порядке: будет' : 'Готово:'} новых узлов — ${r.created}, обновлено — ${r.updated}.`,
    onDone: done,
  });
}

/* выгрузка текущего состава узлов в CSV (для правки в Excel и обратной загрузки) */
function fnExport(M) {
  const lines = [['Узел', 'Операция', 'Количество', 'Узлов на изделие']];
  (M.groups || []).forEach(g => g.items.forEach((i, k) => lines.push([g.name, i.name, String(i.qty).replace('.', ','), k === 0 ? String(g.per_item).replace('.', ',') : ''])));
  if (lines.length === 1) return toast('Узлов пока нет', true);
  downloadCsv(`узлы-${M.routing.product}-v${M.routing.version_no}.csv`, lines);
}
