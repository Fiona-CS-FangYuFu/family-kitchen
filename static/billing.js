let billingData = null, billingDay = '', billingTab = 'members';
let billingDetails = null, billingConfirmation = null;
const cash = value => '¥' + Number(value).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
const paymentLabels = {paid:'已支付',unpaid:'未支付',partial:'部分支付',none:'暂无消费',refund_due:'待退款',refunded:'已退款',cancelled:'已取消'};
const orderRef = id => '#' + String(id).padStart(4, '0');
const billingTime = timestamp => new Date(timestamp.replace(' ', 'T') + 'Z').toLocaleString('zh-CN', {
  timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'
});
const billingIdentity = person => `${esc(person.nickname)}（${esc(person.username)}）`;

function resetBilling() {
  billingData = null;
  billingDay = '';
  billingTab = 'members';
  billingDetails = null;
  billingConfirmation = null;
}

async function loadBilling(isCurrent = () => true) {
  const query = new URLSearchParams({summary:'1'});
  if (billingDay) query.set('date', billingDay);
  const result = await api('/admin/billing?' + query);
  if (!isCurrent()) return;
  billingData = result;
  billingDay = result.date === result.today ? '' : result.date;
}

function renderBilling() {
  if (!billingData) return '<div class="loading">正在整理每日账本…</div>';
  const {date, today, summary, members:people, transactions} = billingData;
  const isToday = date === today;
  const billsVisible = billingTab === 'members';
  return `<div class="billing-page">
    <div class="section-head billing-heading"><div><div class="eyebrow">我的饭票 · 每日收款账本</div>
      <h2>每日收款</h2><p>1 饭票 = 1 元 · 收到转账后手动确认</p></div>
      <button class="ghost small" data-action="refresh">↻ 刷新账本</button></div>
    <div class="billing-datebar"><div class="billing-date-control">
      <button class="ghost small" data-billing-action="previous" aria-label="前一天">‹</button>
      <label for="billing-date">统计日期</label><input id="billing-date" type="date" aria-label="统计日期" value="${date}" max="${today}">
      <button class="ghost small" data-billing-action="next" aria-label="后一天" ${isToday?'disabled':''}>›</button></div>
      <button class="ghost small" data-billing-action="today" ${isToday?'disabled':''}>回到今天</button></div>
    <section class="billing-income"><div>
      <span class="billing-income-label">${isToday?'今日':'当日'}总收益 · 实际收款净额</span>
      <div class="billing-income-total" data-testid="net-income">${cash(summary.net_income)}</div>
      <p>按确认日期统计，已扣除现金退款，已撤销的收款不计入。未扣食材成本。</p></div>
      <div class="billing-income-breakdown"><div><span>当日确认收款</span><b data-testid="cash-received">${cash(summary.cash_received)}</b></div>
      <div><span>当日确认退款</span><b data-testid="cash-refunded">−${cash(summary.cash_refunded)}</b></div></div></section>
    <div class="billing-stats">
      <div><span>当天消费饭票</span><b data-testid="daily-points">${summary.points}<small> 饭票</small></b><p>${summary.order_count} 笔有效订单 · 应收 ${cash(summary.amount_due)}</p></div>
      <div><span>这些订单已支付</span><b data-testid="daily-paid">${cash(summary.amount_paid)}</b><p>已确认收到对应转账</p></div>
      <div><span>这些订单未支付</span><b class="billing-outstanding" data-testid="daily-unpaid">${cash(summary.amount_unpaid)}</b><p>尚待收取的饭钱</p></div>
    </div>
    ${summary.refund_due?`<div class="notice billing-refund-alert">已取消或拒绝的订单中有 ${cash(summary.refund_due)} 待退款。实际退还后，请在对应订单上确认退款。</div>`:''}
    <div class="billing-tabs" role="group" aria-label="账本内容">
      <button data-billing-action="members" aria-pressed="${billsVisible}" class="${billsVisible?'selected':''}">成员每日账单 <small>${people.filter(person=>person.total_orders).length}</small></button>
      <button data-billing-action="transactions" aria-pressed="${!billsVisible}" class="${billsVisible?'':'selected'}">当日收退款记录 <small>${transactions.length}</small></button>
    </div>
    ${billsVisible ? renderMemberBills(people) : renderCashTransactions(transactions)}
    <p class="billing-footnote">按北京时间统计 · 收款与撤销只更正账本，不改变饭票余额</p></div>`;
}

function renderMemberBills(people) {
  if (!people.length) return empty('🥢','还没有成员，先去“家庭成员”邀请家人吧。');
  return `<div class="billing-members">${people.map(person=>`
    <article class="panel billing-member" data-member="${person.id}">
      <div class="billing-member-top"><div class="billing-member-name"><span class="avatar">${esc(person.nickname.slice(0,1))}</span>
        <div><h3>${esc(person.nickname)}</h3><div class="muted">账号 ${esc(person.username)}</div>
        <span class="muted">${person.order_count} 笔有效订单 · 消费 ${person.points} 饭票</span></div></div>
        <span class="billing-status ${person.payment_status}">${paymentLabels[person.payment_status]}</span></div>
      <div class="billing-member-amounts"><div><span>应付</span><b>${cash(person.amount_due)}</b></div>
        <div><span>已支付</span><b>${cash(person.amount_paid)}</b></div>
        <div><span>未支付</span><b class="${person.amount_unpaid?'billing-outstanding':''}">${cash(person.amount_unpaid)}</b></div></div>
      ${person.refund_due?`<div class="notice">另有 ${cash(person.refund_due)} 待退还给这位成员</div>`:''}
      <div class="billing-member-actions">
        <button class="ghost small" data-billing-action="details" data-id="${person.id}">查看明细</button>
        ${person.amount_unpaid?`<button class="small" data-billing-action="pay" data-id="${person.id}">标为已支付</button>`:''}
        ${person.refund_due?`<button class="danger small" data-billing-action="details" data-id="${person.id}">处理退款</button>`:''}
      </div></article>`).join('')}</div>`;
}

function reversalButton(receipt) {
  if (!receipt?.can_reverse) return '';
  return `<button class="danger small" data-billing-action="reverse" data-id="${receipt.id}">撤销收款</button>`;
}

function renderCashTransactions(rows) {
  if (!rows.length) return empty('🧾','这一天还没有确认收款或退款。');
  return `<div class="panel billing-transactions">${rows.map(receipt=>{
    const payment = receipt.type === 'payment';
    const reversed = !!receipt.reversed_at;
    return `<article class="billing-transaction ${reversed?'is-reversed':''}">
      <div class="row"><h3>${esc(receipt.nickname)} · ${payment?'确认收款':'确认退款'}</h3>
        <b class="${payment?'billing-positive':'billing-outstanding'}">${payment?'+':'−'}${cash(receipt.amount)}</b></div>
      <p>${esc(receipt.note||'未填写备注')}</p>
      <div class="muted">账号 ${esc(receipt.username)} · ${billingTime(receipt.created)} · ${esc(receipt.actor_name)}确认</div>
      <div class="billing-order-references">${esc(receipt.order_date)} 的订单 ${receipt.order_ids.map(id=>`<span>${orderRef(id)}</span>`).join('')}</div>
      ${reversed ? `<div class="billing-correction"><strong>已撤销</strong> · ${billingTime(receipt.reversed_at)} · ${esc(receipt.reversed_by)}<p>${esc(receipt.reversal_reason)}</p></div>` : ''}
      ${receipt.has_refund?'<p class="muted">已登记现金退款，无法撤销整笔收款。</p>':''}
      ${reversalButton(receipt)}</article>`;
  }).join('')}</div>`;
}

function renderBillOrder(order, person, result) {
  const receipt = result.receipts.find(record=>record.id===order.receipt_id);
  return `<article class="billing-order" data-order-id="${order.id}">
    <div class="row"><b>${orderRef(order.id)}</b><span class="billing-status ${order.payment_status}">${paymentLabels[order.payment_status]}</span></div>
    <div class="billing-order-items">${order.items.map(item=>`<div class="row"><span>${esc(item.name)} × ${item.quantity}</span><span>${cash(item.price*item.quantity)}</span></div>`).join('')}</div>
    <div class="row"><span class="muted">${labels[order.status]} · ${billingTime(order.created)}</span><b>${order.total} 饭票 / ${cash(order.total)}</b></div>
    ${order.paid_at?`<p class="muted">收款 ${billingTime(order.paid_at)} · ${esc(order.payment_actor)}${order.payment_note?' · '+esc(order.payment_note):''}</p>`:''}
    ${order.refunded_at?`<p class="muted">已退款 ${billingTime(order.refunded_at)}${order.refund_note?' · '+esc(order.refund_note):''}</p>`:''}
    ${receipt?.order_ids.length>1?`<p class="muted">合并收款共 ${receipt.order_ids.length} 单 · ${cash(receipt.amount)}</p>`:''}
    ${order.payment_status==='refund_due'?`<button class="danger small" data-billing-action="refund" data-id="${order.id}">确认退还现金 ${cash(order.total)}</button>`:''}
    ${order.payment_status==='unpaid'?`<button class="small" data-billing-action="pay" data-id="${person.id}" data-single="${order.id}">单独确认本单收款</button>`:''}
    ${reversalButton(receipt)}</article>`;
}

async function showBillDetails(id, current = 1) {
  const person = billingData.members.find(member=>member.id===id);
  if (!person) return;
  const day = billingData.date;
  show(dialogHead(esc(person.nickname)+' · 每日账单')+'<div class="billing-details" aria-live="polite">正在加载明细…</div>');
  const container = modal.querySelector('.billing-details');
  modal.scrollTop = 0;
  try {
    const result = await api(`/admin/billing/members/${id}/orders?date=${day}&page=${current}`);
    if (!modal.open || !container.isConnected) return;
    billingDetails = {...result, day, person};
    container.innerHTML = `<p>账号 ${esc(person.username)} · ${day} · 1 饭票 = 1 元</p>
      ${result.orders.map(order=>renderBillOrder(order, person, result)).join('')||empty('🥢','这位成员当天没有下单。')}
      ${orderPagination(result, id)}`;
  } catch (error) {
    container.textContent = error.message;
  }
}

function confirmBillPayment(id, singleOrder) {
  const person = billingData.members.find(member=>member.id===id);
  const unpaid = singleOrder ? billingDetails.orders.filter(order=>order.id===singleOrder && order.payment_status==='unpaid') : person.unpaid_orders;
  if (!unpaid.length) return;
  const amount = unpaid.reduce((total, order)=>total + order.total, 0);
  const ids = unpaid.map(order=>order.id);
  const date = singleOrder ? billingDetails.day : billingData.date;
  billingConfirmation = {kind:'payment', date, user_id:id, order_ids:ids, amount, request_key:crypto.randomUUID()};
  show(dialogHead('确认这笔转账已到账')+`<form data-billing-form="payment">
    <p>${billingIdentity(person)} · ${date} 的 ${ids.length} 笔未支付订单</p>
    <div class="billing-confirm-amount">${cash(amount)}</div><p class="muted">订单 ${ids.map(orderRef).join('、')}</p>
    ${!singleOrder && amount<person.amount_unpaid?'<p>单次最多确认 200 笔，其余订单仍为未支付。</p>':''}
    <div class="notice">请核实转账已到账。仅登记列出的订单，之后新增的订单仍为未支付。</div>
    <label for="billing-note">收款备注（选填）</label><input id="billing-note" name="note" maxlength="200" placeholder="例如，已收到微信转账">
    <div class="inline-error" role="alert"></div><button class="full" type="submit">确认已收到 ${cash(amount)}</button></form>`);
  modal.scrollTop = 0;
}

function confirmBillRefund(id) {
  const order = billingDetails.orders.find(item=>item.id===id);
  if (!order || order.payment_status !== 'refund_due') return;
  billingConfirmation = {kind:'refund',order_id:id,amount:order.total,request_key:crypto.randomUUID()};
  show(dialogHead('确认现金已退还')+`<form data-billing-form="refund">
    <p>${billingIdentity(billingDetails.person)} · 订单 ${orderRef(id)}</p>
    <div class="billing-confirm-amount">${cash(order.total)}</div>
    <div class="notice">饭票已退回。请通过微信退还现金后再确认。此操作只记账。</div>
    <label for="billing-note">退款备注（选填）</label><input id="billing-note" name="note" maxlength="200" placeholder="例如，已原路退还微信转账">
    <div class="inline-error" role="alert"></div><button class="danger full" type="submit">确认已退还 ${cash(order.total)}</button></form>`);
  modal.scrollTop = 0;
}

function confirmReceiptReversal(receipt) {
  if (!receipt?.can_reverse) return;
  billingConfirmation = {kind:'reversal',receipt_id:receipt.id,request_key:crypto.randomUUID()};
  show(dialogHead('撤销收款')+`<form data-billing-form="reversal">
    <p>${billingIdentity(receipt)} · ${billingTime(receipt.created)} 收款</p>
    <div class="billing-confirm-amount">${cash(receipt.amount)}</div>
    <p>将撤销整笔收款，共 ${receipt.order_ids.length} 单</p>
    <p class="muted">${receipt.order_ids.map(orderRef).join('、')}</p>
    <div class="notice">仅用于更正误记。原收款日的收益会减少 ${cash(receipt.amount)}，有效订单恢复未支付。不会发起转账或改变饭票余额。</div>
    <label for="billing-reversal-reason">撤销原因</label>
    <input id="billing-reversal-reason" name="reason" required maxlength="200" placeholder="例如，选错了收款成员">
    <div class="inline-error" role="alert"></div><button class="danger full" type="submit">确认撤销收款</button></form>`);
  modal.scrollTop = 0;
}

async function selectBillingDate(day) {
  billingDay = day;
  try {
    await load();
  } catch (error) {
    if (billingData && billingDay === day) {
      billingDay = billingData.date === billingData.today ? '' : billingData.date;
      const input = root.querySelector('#billing-date');
      if (input) input.value = billingData.date;
    }
    toast(error.message);
  }
}

document.addEventListener('click', async event=>{
  const pager = event.target.closest('.billing-details [data-order-page]');
  if (pager && !pager.disabled) return showBillDetails(billingDetails.person.id, Number(pager.dataset.orderPage));
  const button = event.target.closest('[data-billing-action]');
  if (!button || button.disabled || !billingData) return;
  const action = button.dataset.billingAction, id = Number(button.dataset.id);
  if (action === 'details') return showBillDetails(id);
  if (action === 'pay') return confirmBillPayment(id, Number(button.dataset.single));
  if (action === 'refund') return confirmBillRefund(id);
  if (action === 'reverse') {
    const records = button.closest('.billing-details') ? billingDetails.receipts : billingData.transactions;
    return confirmReceiptReversal(records.find(row=>row.type==='payment' && row.id===id));
  }
  if (action === 'members' || action === 'transactions') {
    billingTab = action;
    render();
    root.querySelector(`[data-billing-action="${action}"]`).focus({preventScroll:true});
  }
  if (action === 'today') return selectBillingDate('');
  if (action === 'previous' || action === 'next') {
    const value = new Date(billingData.date+'T12:00:00Z');
    value.setUTCDate(value.getUTCDate() + (action==='previous'?-1:1));
    await selectBillingDate(value.toISOString().slice(0,10));
  }
});

document.addEventListener('change', async event=>{
  if (event.target.id !== 'billing-date') return;
  const day = event.target.value;
  if (!day || day > billingData.today) {
    event.target.value = billingData.date;
    return;
  }
  await selectBillingDate(day);
});

document.addEventListener('submit', async event=>{
  const form = event.target;
  if (!form.dataset.billingForm) return;
  event.preventDefault();
  const button = form.querySelector('button[type=submit]');
  if (button.disabled || !billingConfirmation) return;
  button.disabled = true;
  const errorBox = form.querySelector('.inline-error');
  errorBox.textContent = '';
  const confirmation = billingConfirmation;
  const action = confirmation.kind;
  const messages = {payment:'已确认收款，账本已更新',refund:'已确认现金退款，收益已更新',reversal:'已撤销收款，原收款日的收益已更正'};
  try {
    await api(`/admin/billing/${action}s`, {method:'POST',body:{...confirmation,...Object.fromEntries(new FormData(form))}});
  } catch (error) {
    errorBox.textContent = error.message;
    button.disabled = false;
    return;
  }
  if (billingConfirmation !== confirmation || user?.role !== 'admin') return;
  if (form.isConnected) modal.close();
  billingConfirmation = null;
  try {
    if (page === 'wallet') await load();
    toast(messages[action]);
  } catch {
    toast('记账已完成，请刷新账本查看结果');
  }
});
