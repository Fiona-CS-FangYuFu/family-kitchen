/* Turn historical audit payloads into a readable, grouped activity feed. */
function auditEntry(record, people) {
  let detail = {};
  try {
    const parsed = JSON.parse(record.detail);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) detail = parsed;
  } catch (_) { /* Older or incomplete records still get a readable fallback. */ }
  const member = people.find(person => person.id === detail.member);
  const memberName = member?.nickname || '这位成员';
  switch (record.action) {
    case '保存菜品':
      return {type:'menu', title:'更新了菜单', detail:detail.name ? `保存菜品「${detail.name}」${detail.category ? ' · '+detail.category : ''}` : '保存了菜品信息', tag:'菜单管理'};
    case '调整积分': {
      const delta = Number.isFinite(detail.delta) ? detail.delta : 0;
      return {type:'points', title:`为${memberName}${delta < 0 ? '扣回' : '发放'}饭票`, detail:detail.reason || '调整了成员的饭票余额', amount:`${delta > 0 ? '+' : ''}${delta}`, negative:delta < 0, tag:'饭票调整'};
    }
    case '订单状态变更': {
      const titles = {accepted:'接下了一笔订单', cooking:'开始制作这餐饭', completed:'这一餐，可以开饭啦', cancelled:'取消了一笔订单', rejected:'拒绝了一笔订单'};
      return {type:'orders', title:titles[detail.status] || '更新了订单状态', detail:detail.reason || '已同步更新订单进度', reference:detail.order ? `订单 #${String(detail.order).padStart(4,'0')}` : '订单处理', tag:labels[detail.status] || '订单处理'};
    }
    case '确认现金收款':
      return {type:'cash', title:`确认收到${memberName}的转账`, detail:detail.reason || `${detail.date || ''} 的点餐账单已支付`, reference:detail.receipt ? `收款 #${detail.receipt}` : '', amount:`¥${detail.amount}`, tag:'收款记账'};
    case '撤销收款':
      return {type:'cash', title:`撤销了${memberName}的收款记录`, detail:detail.reason, reference:`收款 #${detail.receipt} · 更正原收款日的金额`, amount:`¥${detail.amount}`, negative:true, tag:'撤销收款'};
    case '确认现金退款':
      return {type:'cash', title:`已向${memberName}退还现金`, detail:detail.reason || '已确认退还取消订单的现金', amount:`−¥${detail.amount}`, negative:true, tag:'退款记账'};
    case '创建邀请':
      return {type:'invites', title:'生成了一个邀请码', detail:`邀请家人和朋友入座，有效期 ${detail.expires_in_days || 7} 天`, tag:'邀请成员'};
    case '停用邀请码':
      return {type:'invites', title:'停用了一个邀请码', detail:'该邀请码已不能用于加入，已加入的成员不受影响', reference:detail.token ? `邀请码 ${detail.token}` : '', tag:'邀请管理'};
    case '生成密码重置码':
      return {type:'account', title:`为${memberName}生成了重置码`, detail:'重置码有效期为 15 分钟，成员可用它设置新密码。', tag:'账号管理'};
    case '重置成员密码':
      return {type:'account', title:`${memberName}已重置密码`, detail:'该账号原有的登录已失效。', tag:'账号管理'};
    default:
      return {type:'other', title:record.action || '完成了一次操作', detail:'操作已记录', tag:'其他操作'};
  }
}

function auditIcon(type) {
  const paths = {
    menu:'<path d="M4 11h16M5 15h14M8 5v3m4-3v3m4-3v3M4 19h16"/>',
    orders:'<path d="M8 4H5v16h14V4h-3M9 3h6v4H9zM8 12h8M8 16h5"/>',
    cash:'<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18m-5 5h2"/>',
    points:'<path d="M3 7h18v4a2 2 0 0 0 0 4v3H3v-3a2 2 0 0 0 0-4V7zM15 8v2m0 3v1m0 3v1"/>',
    invites:'<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2m3-11v6m-3-3h6"/>',
    account:'<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"/>',
    other:'<path d="M4 12h4l3-7 3 14 3-7h3"/>'
  };
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[type] || paths.other}</svg>`;
}

function auditDate(value) {
  return new Date(value.replace(' ', 'T') + 'Z');
}

function renderAudit(records, people, filter) {
  const now = new Date();
  const dateKey = date => `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
  const today = dateKey(now);
  const yesterdayDate = new Date(now);
  yesterdayDate.setDate(now.getDate() - 1);
  const yesterday = dateKey(yesterdayDate);
  const entries = records.map(record => ({...record, view:auditEntry(record, people), date:auditDate(record.created)}));
  const categories = [['all','全部记录'],['menu','菜单'],['orders','订单'],['points','饭票'],['invites','邀请'],['cash','收退款'],['account','账号']];
  const selected = entries.filter(entry => filter === 'all' || entry.view.type === filter);
  const groups = new Map();
  for (const entry of selected) {
    const day = dateKey(entry.date);
    if (!groups.has(day)) groups.set(day, []);
    groups.get(day).push(entry);
  }
  const sections = [...groups].map(([day, items]) => {
    const date = items[0].date;
    const dayTitle = day === today ? '今天' : day === yesterday ? '昨天' : date.toLocaleDateString('zh-CN',{month:'long',day:'numeric'});
    const fullDate = date.toLocaleDateString('zh-CN',{year:'numeric',month:'long',day:'numeric',weekday:'long'});
    return `<section class="audit-day" aria-label="${esc(fullDate)}的操作"><div class="audit-day-heading"><h3>${esc(dayTitle)}</h3><span>${esc(fullDate)} · ${items.length} 条</span></div><div class="audit-timeline">${items.map(entry => {
      const view = entry.view;
      return `<article class="audit-event audit-${view.type}"><div class="audit-marker">${auditIcon(view.type)}</div><div class="audit-event-card"><div class="audit-event-meta"><span class="audit-person"><span class="audit-person-dot">${esc(entry.nickname.slice(0,1))}</span>${esc(entry.nickname)}</span><time datetime="${esc(entry.date.toISOString())}" title="${esc(entry.date.toLocaleString('zh-CN'))}">${esc(entry.date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}))}</time></div><div class="audit-event-main"><h3>${esc(view.title)}</h3>${view.amount !== undefined ? `<span class="audit-amount ${view.negative ? 'negative' : ''}">${esc(view.amount)}${view.type==='cash'?'':'<small>饭票</small>'}</span>` : `<span class="audit-type">${esc(view.tag)}</span>`}</div><p class="audit-description">${esc(view.detail)}</p>${view.reference ? `<div class="audit-reference">${esc(view.reference)}</div>` : ''}</div></article>`;
    }).join('')}</div></section>`;
  }).join('');
  return `<div class="audit-page"><div class="section-head audit-heading"><div><div class="eyebrow">家庭管理 · 点滴留痕</div><h2>操作记录</h2><p>菜单、饭票和每一餐的进度，都记在这里。</p></div><button class="ghost small audit-refresh" data-action="refresh">↻ 刷新记录</button></div><div class="audit-summary"><div><span>最近记录</span><strong>${records.length}<small> 条</small></strong><p>展示最近 100 条操作</p></div><div><span>今日操作</span><strong>${entries.filter(entry=>dateKey(entry.date)===today).length}<small> 次</small></strong><p>在这些记录中，今天的足迹</p></div><div><span>饭票调整</span><strong>${entries.filter(entry=>entry.view.type==='points').length}<small> 次</small></strong><p>每一份饭票，都有来处</p></div></div><div class="audit-filters" role="group" aria-label="按操作类型筛选">${categories.map(([key,label])=>`<button data-audit-filter="${key}" aria-pressed="${filter===key}" class="${filter===key?'selected':''}">${label}<span>${key==='all'?records.length:entries.filter(entry=>entry.view.type===key).length}</span></button>`).join('')}</div>${sections || `<div class="audit-empty">${auditIcon('other')}<h3>${records.length ? '还没有这类操作' : '这里将记下小饭馆的日常'}</h3><p>${records.length ? '试试其他分类，看看最近的变化。' : '发布菜单、发放饭票或处理订单后，记录就会出现在这里。'}</p></div>`}<div class="audit-footnote">仅管理员可见 · 按最新操作排列</div></div>`;
}
