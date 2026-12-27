let billingData=null, billingDay='', billingTab='members', billingConfirmation=null;
const cash=value=>'¥'+Number(value).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const paymentLabels={paid:'已支付',unpaid:'未支付',partial:'部分支付',none:'暂无消费',refund_due:'待退款',refunded:'已退款',cancelled:'已取消'};
async function loadBilling(){billingData=await api('/admin/billing'+(billingDay?'?date='+encodeURIComponent(billingDay):''));billingDay=billingData.date}

function renderBilling(){
  if(!billingData)return '<div class="loading">正在整理每日账本…</div>';
  const b=billingData,s=b.summary;
  return `<div class="billing-page"><div class="section-head billing-heading"><div><div class="eyebrow">我的饭票 · 每日收款账本</div><h2>每一餐，都算得清楚。</h2><p>1 饭票 = 1 元 · 微信转账后，由你手动确认收款</p></div><button class="ghost small" data-action="refresh">↻ 刷新账本</button></div><div class="billing-datebar"><div class="billing-date-control"><button class="ghost small" data-billing-action="previous" aria-label="前一天">‹</button><label for="billing-date">统计日期</label><input id="billing-date" type="date" value="${esc(b.date)}" max="${esc(b.today)}"><button class="ghost small" data-billing-action="next" aria-label="后一天" ${b.date>=b.today?'disabled':''}>›</button></div><button class="ghost small" data-billing-action="today" ${b.date===b.today?'disabled':''}>回到今天</button></div><section class="billing-income"><div><span class="billing-income-label">${b.date===b.today?'今日':'当日'}总收益 · 实际收款净额</span><div class="billing-income-total" data-testid="net-income">${cash(s.net_income)}</div><p>按收款确认日期统计，已扣除当日确认的现金退款；未扣食材成本。</p></div><div class="billing-income-breakdown"><div><span>当日确认收款</span><b data-testid="cash-received">${cash(s.cash_received)}</b></div><div><span>当日确认退款</span><b data-testid="cash-refunded">−${cash(s.cash_refunded)}</b></div></div></section><div class="billing-stats"><div><span>当天消费饭票</span><b data-testid="daily-points">${s.points}<small> 饭票</small></b><p>${s.order_count} 笔有效订单 · 应收 ${cash(s.amount_due)}</p></div><div><span>这些订单已支付</span><b data-testid="daily-paid">${cash(s.amount_paid)}</b><p>已确认收到对应转账</p></div><div><span>这些订单未支付</span><b class="billing-outstanding" data-testid="daily-unpaid">${cash(s.amount_unpaid)}</b><p>尚待收取的饭钱</p></div></div>${s.refund_due?`<div class="notice billing-refund-alert">有 ${cash(s.refund_due)} 已收款订单被取消，等待你退还现金并确认。取消的订单已从有效消费中扣除，实际收款会在确认退款后扣减。</div>`:''}<div class="billing-tabs" role="group" aria-label="账本内容"><button data-billing-action="members" aria-pressed="${billingTab==='members'}" class="${billingTab==='members'?'selected':''}">成员每日账单 <small>${b.members.filter(m=>m.orders.length).length}</small></button><button data-billing-action="transactions" aria-pressed="${billingTab==='transactions'}" class="${billingTab==='transactions'?'selected':''}">当日收退款记录 <small>${b.transactions.length}</small></button></div>${billingTab==='members'?renderMemberBills(b.members):renderCashTransactions(b.transactions)}<p class="billing-footnote">按北京时间统计 · 饭票消费不等于现金到账 · 收款确认只记账，不会再次扣饭票</p></div>`;
}

function renderMemberBills(people){
  return `<div class="billing-members">${people.map(m=>`<article class="panel billing-member" data-member="${m.id}"><div class="billing-member-top"><div class="billing-member-name"><span class="avatar">${esc(m.nickname.slice(0,1))}</span><div><h3>${esc(m.nickname)}</h3><span class="muted">${m.order_count} 笔有效订单 · 消费 ${m.points} 饭票</span></div></div><span class="billing-status ${m.payment_status}">${paymentLabels[m.payment_status]}</span></div><div class="billing-member-amounts"><div><span>应付</span><b>${cash(m.amount_due)}</b></div><div><span>已支付</span><b>${cash(m.amount_paid)}</b></div><div><span>未支付</span><b class="${m.amount_unpaid?'billing-outstanding':''}">${cash(m.amount_unpaid)}</b></div></div>${m.refund_due?`<div class="notice">另有 ${cash(m.refund_due)} 待退还给这位成员</div>`:''}<div class="billing-member-actions"><button class="ghost small" data-billing-action="details" data-id="${m.id}">查看明细</button>${m.amount_unpaid?`<button class="small" data-billing-action="pay" data-id="${m.id}">标为已支付</button>`:''}${m.refund_due?`<button class="danger small" data-billing-action="details" data-id="${m.id}">处理退款</button>`:''}</div></article>`).join('')}</div>`;
}

function renderCashTransactions(rows){
  return rows.length?`<div class="panel billing-transactions">${rows.map(r=>`<article class="billing-transaction"><div><div class="row"><h3>${esc(r.nickname)} · ${r.type==='payment'?'确认收款':'确认退款'}</h3><b class="${r.type==='payment'?'billing-positive':'billing-outstanding'}">${r.type==='payment'?'+':'−'}${cash(r.amount)}</b></div><p>${esc(r.note||'未填写备注')}</p><div class="muted">${when(r.created)} · ${esc(r.actor_name)}确认 · ${esc(r.order_date)} 的订单</div><div class="billing-order-references">${r.order_ids.map(id=>`<span>#${String(id).padStart(4,'0')}</span>`).join('')}</div></div></article>`).join('')}</div>`:empty('🧾','这一天还没有确认收款或退款。');
}

function showBillDetails(id){
  const m=billingData.members.find(m=>m.id===id);
  show(dialogHead(esc(m.nickname)+' · 每日账单')+`<p>${esc(billingData.date)} · 1 饭票 = 1 元</p>${m.orders.map(o=>`<article class="billing-order"><div class="row"><b>#${String(o.id).padStart(4,'0')}</b><span class="billing-status ${o.payment_status}">${paymentLabels[o.payment_status]}</span></div><div class="billing-order-items">${o.items.map(i=>`<div class="row"><span>${esc(i.name)} × ${i.quantity}</span><span>${cash(i.price*i.quantity)}</span></div>`).join('')}</div><div class="row"><span class="muted">${labels[o.status]} · ${when(o.created)}</span><b>${o.total} 饭票 / ${cash(o.total)}</b></div>${o.paid_at?`<p class="muted">收款：${when(o.paid_at)} · ${esc(o.payment_actor)}${o.payment_note?' · '+esc(o.payment_note):''}</p>`:''}${o.refunded_at?`<p class="muted">已退款：${when(o.refunded_at)}${o.refund_note?' · '+esc(o.refund_note):''}</p>`:''}${o.payment_status==='refund_due'?`<button class="danger small" data-billing-action="refund" data-id="${o.id}">确认退还现金 ${cash(o.total)}</button>`:''}</article>`).join('')||empty('🥢','这位成员当天没有下单。')}`);
}

function confirmBillPayment(id){
  const m=billingData.members.find(m=>m.id===id);
  const unpaid=m.orders.filter(o=>o.payment_status==='unpaid');
  if(!unpaid.length)return;
  billingConfirmation={kind:'payment',date:billingData.date,user_id:id,order_ids:unpaid.map(o=>o.id),amount:m.amount_unpaid,request_key:crypto.randomUUID()};
  show(dialogHead('确认这笔转账已到账')+`<form data-billing-form="payment"><p>${esc(m.nickname)} · ${esc(billingData.date)} 的 ${unpaid.length} 笔未支付订单</p><div class="billing-confirm-amount">${cash(m.amount_unpaid)}</div><p class="muted">订单：${unpaid.map(o=>'#'+String(o.id).padStart(4,'0')).join('、')}</p><div class="notice">请先核实微信转账已到账，再确认。仅登记当前列出的订单，之后新增的订单仍为未支付。</div><label for="billing-note">收款备注（选填）</label><input id="billing-note" name="note" maxlength="200" placeholder="例如：已收到微信转账"><div class="inline-error" role="alert"></div><button class="full" type="submit">确认已收到 ${cash(m.amount_unpaid)}</button></form>`);
}

function confirmBillRefund(id){
  const o=billingData.members.flatMap(m=>m.orders).find(o=>o.id===id);
  if(!o||o.payment_status!=='refund_due')return;
  billingConfirmation={kind:'refund',order_id:id,amount:o.total,request_key:crypto.randomUUID()};
  show(dialogHead('确认现金已退还')+`<form data-billing-form="refund"><p>已取消订单 #${String(id).padStart(4,'0')}</p><div class="billing-confirm-amount">${cash(o.total)}</div><div class="notice">饭票已随订单取消退回。请另外通过微信退还这笔现金，再点击确认；此操作不会自动转账。</div><label for="billing-note">退款备注（选填）</label><input id="billing-note" name="note" maxlength="200" placeholder="例如：已原路退还微信转账"><div class="inline-error" role="alert"></div><button class="danger full" type="submit">确认已退还 ${cash(o.total)}</button></form>`);
}

document.addEventListener('click',async event=>{
  const button=event.target.closest('[data-billing-action]');
  if(!button||button.disabled)return;
  const action=button.dataset.billingAction,id=Number(button.dataset.id);
  try{
    if(action==='details')showBillDetails(id);
    if(action==='pay')confirmBillPayment(id);
    if(action==='refund')confirmBillRefund(id);
    if(action==='members'||action==='transactions'){billingTab=action;render();root.querySelector(`[data-billing-action="${action}"]`).focus({preventScroll:true})}
    if(['previous','next','today'].includes(action)){
      if(action==='today')billingDay=billingData.today;
      else{const value=new Date(billingDay+'T12:00:00Z');value.setUTCDate(value.getUTCDate()+(action==='previous'?-1:1));billingDay=value.toISOString().slice(0,10)}
      await load();
    }
  }catch(error){toast(error.message)}
});
document.addEventListener('change',async event=>{
  if(event.target.id!=='billing-date')return;
  const day=event.target.value;
  if(!day||day>billingData.today){event.target.value=billingData.date;return}
  billingDay=day;
  try{await load()}catch(error){toast(error.message)}
});
document.addEventListener('submit',async event=>{
  const form=event.target;
  if(!form.dataset.billingForm)return;
  event.preventDefault();
  const button=form.querySelector('button[type=submit]');
  if(button.disabled)return;
  button.disabled=true;
  const errorBox=form.querySelector('.inline-error');
  errorBox.textContent='';
  const confirmation=billingConfirmation;
  try{
    const note=new FormData(form).get('note');
    await api('/admin/billing/'+(confirmation.kind==='payment'?'payments':'refunds'),{method:'POST',body:{...confirmation,note}});
    modal.close();billingConfirmation=null;
    await load();
    toast(confirmation.kind==='payment'?'已确认收款，账本已更新':'已确认现金退款，收益已更新');
  }catch(error){errorBox.textContent=error.message}finally{button.disabled=false}
});
