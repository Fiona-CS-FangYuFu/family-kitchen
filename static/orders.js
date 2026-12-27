let orderList = null;
let latestPendingId = 0;

function updatePending(summary) {
  if (summary.latest_pending_id > latestPendingId) {
    latestPendingId = summary.latest_pending_id;
    beep();
    toast(`厨房有 ${summary.pending_count} 笔订单待接单`);
  }
}

function orderCard(order, readOnly = false) {
  const kitchen = page === 'kitchen';
  const actions = [];
  if (kitchen && !readOnly) {
    if (order.status === 'pending') actions.push(['accepted', '接单'], ['rejected', '拒单']);
    if (order.status === 'accepted') actions.push(['cooking', '开始制作']);
    if (order.status === 'cooking') actions.push(['completed', '开饭啦']);
    if (['pending', 'accepted', 'cooking'].includes(order.status)) actions.push(['cancelled', '取消订单']);
  } else if (!readOnly && order.status === 'pending') {
    actions.push(['cancelled', '取消订单']);
  }
  const identity = kitchen ? `${esc(order.nickname)} · ${esc(order.username)} · ` : '';
  return `<article class="panel" data-order-id="${order.id}">
    <div class="row"><div><b>#${String(order.id).padStart(4,'0')}</b>
      <span class="muted">${identity}${when(order.created)}</span></div>
      <span class="badge ${order.status}">${labels[order.status]}</span></div>
    ${order.items.map(item=>`<div class="order-item row"><span>${esc(item.name)} × ${item.quantity}</span><span>${item.price*item.quantity} 饭票</span></div>`).join('')}
    <div class="row"><p>${order.note?'备注：'+esc(order.note):'没有特殊口味备注'}</p><b>合计 ${order.total} 饭票</b></div>
    ${order.reason?`<div class="notice">处理原因：${esc(order.reason)}</div>`:''}
    <div class="history">${order.history.map(step=>labels[step.status]).join(' → ')}</div>
    <div class="order-actions">${actions.map(([status,label])=>`<button class="small ${['cancelled','rejected'].includes(status)?'danger':''}" data-action="status" data-id="${order.id}" data-status="${status}">${label}</button>`).join('')}</div>
  </article>`;
}

function orderPagination(result, memberId = null) {
  const current = result.page;
  const pages = result.total_pages;
  const button = (label, destination, disabled) => `<button class="ghost small" data-order-page="${destination}" ${disabled?'disabled':''}>${label}</button>`;
  return `<div class="order-pagination" role="group" aria-label="订单分页" data-page="${current}" data-pages="${pages}" data-total="${result.total}" data-member="${memberId??''}">
    <div class="muted" aria-live="polite">共 ${result.total} 笔订单 · 每页 ${result.page_size} 条${pages===1 && result.total?' · 第 1 / 1 页':''}</div>
    ${pages>1 ? `<div class="order-page-controls">
      ${pages>3 ? button('首页',1,current===1) : ''}
      ${button('上一页',current-1,current===1)}
      <span aria-live="polite">第 ${current} / ${pages} 页</span>
      ${button('下一页',current+1,current===pages)}
      ${pages>3 ? button('末页',pages,current===pages) : ''}
    </div>` : ''}
  </div>`;
}

function renderOrders() {
  const kitchen = page === 'kitchen';
  const description = kitchen ? `${orderList.pending_count} 笔待接单 · 每 10 秒自动更新` : '期待每一顿热乎乎的饭。';
  const placeholder = kitchen ? '家人下单后，订单会显示在这里。' : '还没有订单，先去看看菜单吧。';
  return `<div class="section-head order-heading"><div>
    <h2>${kitchen?'厨房订单':'我的订单'}</h2><p>${description}</p></div>
    ${kitchen?'<button class="ghost small" data-action="sound">开启声音提醒</button>':''}</div>
    ${orderList.orders.map(order=>orderCard(order)).join('')||empty('🧾',placeholder)}
    ${orderPagination(orderList)}`;
}

async function showMemberOrders(memberId, current = 1) {
  const member = members.find(person=>person.id===memberId);
  if (!member || user?.role !== 'admin') return;
  show(dialogHead(esc(member.nickname)+' · 订单')+'<div class="member-orders" aria-live="polite">正在加载订单…</div>');
  const container = modal.querySelector('.member-orders');
  modal.scrollTop = 0;
  try {
    const result = await api(`/orders?user_id=${memberId}&page=${current}`);
    if (!modal.open || !container.isConnected) return;
    container.innerHTML = `<p>账号 ${esc(member.username)} · 请在厨房订单中接单和更新进度。</p>
      ${result.orders.map(order=>orderCard(order,true)).join('')||empty('🧾','这位成员还没有下过单。')}
      ${orderPagination(result,memberId)}`;
  } catch (error) {
    container.textContent = error.message;
  }
}

document.addEventListener('click', async event=>{
  const button = event.target.closest('button[data-order-page]');
  if (!button || button.disabled || button.closest('.billing-details')) return;
  const destination = Number(button.dataset.orderPage);
  const memberId = Number(button.closest('.order-pagination').dataset.member);
  if (memberId) return showMemberOrders(memberId,destination);
  try {
    if (await load({orderPage:destination})) root.querySelector('.order-heading')?.scrollIntoView();
  } catch (error) {
    toast(error.message);
  }
});
