const root=document.querySelector('#app'), modal=document.querySelector('#modal');
const dishCategories=['荤菜','素菜','饮料','汤类','大餐'];
const labels={pending:'待接单',accepted:'已接单',cooking:'制作中',completed:'已完成',cancelled:'已取消',rejected:'已拒绝'};
const adminNav = [['kitchen','厨房订单'],['manage','管理菜单'],['members','家庭成员'],['wallet','我的饭票'],['audit','操作记录']];
const memberNav = [['menu','今日菜单'],['orders','我的订单'],['wallet','我的饭票']];
let user=null,csrf='',page='menu',dishes=[],cart={},members=[],invites=[],ledger=[],audit=[],sound=null,polling=false,orderKey=null,pointKey=null,offline=false,auditFilter='all',menuCategory='全部',manageCategory='全部';
let loadVersion = 0, loading = false;
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=()=>Object.values(cart).reduce((s,i)=>s+i.price*i.quantity,0);
const count=()=>Object.values(cart).reduce((s,i)=>s+i.quantity,0);
const empty=(icon,text)=>`<div class="empty"><div class="empty-icon">${icon}</div>${text}</div>`;
const when=s=>new Date(s+'Z').toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
function toast(message){const el=document.querySelector('#toast');el.textContent=message;el.style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>el.style.display='none',4000)}
async function api(path,options={}) {
  const token = csrf;
  const response = await fetch('/api'+path,{...options,headers:{...(options.body instanceof FormData?{}:{'Content-Type':'application/json'}),'X-CSRF-Token':token,...options.headers},body:options.body instanceof FormData?options.body:options.body?JSON.stringify(options.body):undefined});
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401 && user && token === csrf && path !== '/session') await load();
    throw new Error(result.error||'操作失败');
  }
  return result;
}
function clearAccount() {
  user=null; csrf=''; page='menu'; dishes=[]; cart={}; members=[]; invites=[]; ledger=[]; audit=[];
  orderList=null; latestPendingId=0; orderKey=null; pointKey=null; offline=false;
  auditFilter='all'; menuCategory='全部'; manageCategory='全部';
  resetBilling();
  if (sound) sound.close();
  sound=null;
  modal.close();
  document.querySelector('#modal-content').replaceChildren();
  document.querySelector('#toast').style.display='none';
  root.innerHTML='<main class="loading">正在加载…</main>';
}
function show(content){document.querySelector('#modal-content').innerHTML=content;if(!modal.open)modal.showModal()}
const dialogHead=title=>`<div class="dialog-head"><h2>${title}</h2><button class="close" data-action="close" aria-label="关闭">×</button></div>`;
function render() {
  if (!user) return login();
  const admin = user.role === 'admin';
  const nav = admin ? adminNav : memberNav;
  root.innerHTML=`<div class="wrap"><header><div class="brand">家常<span>OUR FAMILY KITCHEN</span></div>
    <div class="userbox"><span class="badge">${admin?'管理员':`${user.balance} 饭票`}</span><span class="avatar">${esc(user.nickname.slice(0,1))}</span><span class="name">${esc(user.nickname)}</span><button class="ghost small" data-action="logout">退出</button></div></header>
    <nav aria-label="主导航">${nav.map(([id,name])=>`<button class="${page===id?'active':''}" data-page="${id}">${name}</button>`).join('')}</nav>
    ${offline?'<div class="offline">连接暂时中断，正在尝试更新。<button class="ghost small" data-action="refresh">重试</button></div>':''}<main>${content()}</main><footer>一餐一饭，都是家的味道 · 积分仅供家庭娱乐</footer></div>
    ${!admin&&page==='menu'&&count()?`<div class="cartbar"><div><b>已选 ${count()} 份 · ${money()} 饭票</b><small>余额 ${user.balance} · 结算后 ${user.balance-money()}</small></div><button data-action="checkout">去下单 →</button></div>`:''}`;
}
function content(){if(page==='menu')return `<section class="hero"><div><div class="eyebrow">MADE AT HOME, WITH LOVE</div><h1>今天，也要<br class="mobile-break">好好吃饭。</h1><p>挑几道喜欢的菜，把剩下的交给家里的大厨。</p></div><div class="hero-art" aria-hidden="true">🍲</div></section><div class="section-head"><h2>今天想吃什么？</h2><span class="muted">${visibleDishes().length} 道家常味</span></div>${categoryBar()}<div class="grid">${visibleDishes().map(d=>dishCard(d)).join('')}</div>${!visibleDishes().length?empty('🥢',menuCategory==='全部'?'大厨还在准备菜单，稍后再来看看。':`今天还没有供应${menuCategory}，看看其他分类吧。`):''}`;
if(page==='manage')return `<div class="section-head"><div><h2>今天你来掌勺</h2><p>调整菜单与份数，让家人选到喜欢的味道。</p></div><div class="toolbar"><button class="ghost small" data-action="refresh">刷新菜单</button><button data-action="edit-dish">＋ 添加菜品</button></div></div>${categoryBar(true)}<div class="grid">${visibleDishes(true).map(d=>dishCard(d,true)).join('')}</div>${!visibleDishes(true).length?empty('🍳',manageCategory==='全部'?'先添加一道拿手菜吧。':`这个分类还没有菜品，添加一道${manageCategory}吧。`):''}`;
if(page==='orders'||page==='kitchen')return renderOrders();
if(page==='wallet'&&user.role==='admin')return renderBilling();
if(page==='wallet')return `<div class="panel"><span class="muted">${esc(user.nickname)}的饭票余额</span><div class="balance">${user.balance}<span class="muted"> 饭票</span></div><p>好好吃饭，也记得帮大厨洗个碗。</p></div><div class="section-head"><h2>饭票明细</h2></div>${ledgerHTML(ledger)}`;
if(page==='members')return `<div class="section-head"><div><h2>家人和朋友</h2><p>邀请大家入座，管理每个人的订单和饭票。</p></div><button data-action="invite">生成邀请码</button></div><details class="panel"><summary>邀请码记录 · ${invites.filter(i=>i.status==='active').length} 个可用</summary>${invites.map(i=>`<div class="ledger-row row"><div><code>${esc(i.token)}</code><div class="muted">${new Date(i.expires*1000).toLocaleString('zh-CN')} 到期</div></div><div class="toolbar"><span class="badge">${({active:'可使用',used:'已使用',expired:'已过期',revoked:'已停用'})[i.status]}</span>${i.status==='active'?`<button class="ghost small" data-action="copy-code" data-code="${esc(i.token)}">复制邀请码</button><button class="danger small" data-action="revoke-invite" data-token="${esc(i.token)}">停用</button>`:''}</div></div>`).join('')||'<p>还没有生成邀请码。</p>'}</details>${members.map(memberCard).join('')}`;
if(page==='audit')return renderAudit(audit,members,auditFilter)}

function memberCard(person) {
  return `<div class="panel row member-card">
    <div><h3>${esc(person.nickname)} <span class="badge">${person.role==='admin'?'大厨':'成员'}</span></h3>
      <span class="muted">${esc(person.username)}</span></div>
    <div class="toolbar"><span class="price">${person.balance}<small> 饭票</small></span>
      <button class="small" data-action="points" data-id="${person.id}">调整饭票</button>
      <button class="ghost small" data-action="member-orders" data-id="${person.id}">查看订单</button>
      <button class="ghost small" data-action="member-ledger" data-id="${person.id}">积分明细</button>
      ${person.role==='member'?`<button class="ghost small" data-action="reset-member" data-id="${person.id}">重置密码</button>`:''}
    </div></div>`;
}
function visibleDishes(manage=false){const selected=manage?manageCategory:menuCategory;return dishes.filter(d=>(manage||d.active)&&(selected==='全部'||(d.category||'未分类')===selected))}
function categoryBar(manage=false){const pool=dishes.filter(d=>manage||d.active),selected=manage?manageCategory:menuCategory,icons={'全部':'🍽️','荤菜':'🥩','素菜':'🥬','饮料':'🧃','汤类':'🥣','大餐':'🍲','未分类':'📋'},categories=['全部',...dishCategories,...(pool.some(d=>!d.category||d.category==='未分类')?['未分类']:[])];return `<div class="category-tabs" role="group" aria-label="${manage?'管理菜品分类':'菜单分类'}">${categories.map(c=>`<button data-dish-category="${c}" data-scope="${manage?'manage':'menu'}" class="${selected===c?'selected':''}" aria-pressed="${selected===c}"><span aria-hidden="true">${icons[c]}</span>${c}<small>${c==='全部'?pool.length:pool.filter(d=>(d.category||'未分类')===c).length}</small></button>`).join('')}</div>`}
function dishCard(d,manage=false){return `<article class="card"><div class="dish-art">${d.image?`<img src="${esc(d.image)}" alt="${esc(d.name)}" loading="lazy">`:esc(d.emoji)}</div><div class="card-body"><div class="dish-heading"><h3>${esc(d.name)}</h3><span class="dish-category">${esc(d.category||'未分类')}</span></div><p class="desc">${esc(d.description)}</p><span class="muted">${!d.active?'已下架':d.stock?`还可点 ${d.stock} 份`:'今天已售罄'}</span><div class="card-foot"><span class="price">${d.price}<small> 饭票</small></span>${manage?`<button class="ghost small" data-action="edit-dish" data-id="${d.id}">编辑</button>`:`<div class="quantity">${cart[d.id]?`<button class="ghost" data-action="minus" data-id="${d.id}" aria-label="减少${esc(d.name)}">−</button><span>${cart[d.id].quantity}</span>`:''}<button data-action="plus" data-id="${d.id}" ${d.stock<=(cart[d.id]?.quantity||0)?'disabled':''} aria-label="添加${esc(d.name)}">＋</button></div>`}</div></div></article>`}
function ledgerHTML(rows){return `<div class="panel">${rows.map(l=>`<div class="ledger-row"><div class="row"><b>${esc(l.reason)}</b><span class="price">${l.delta>0?'+':''}${l.delta}</span></div><div class="row muted"><span>${when(l.created)} · ${esc(l.actor_name)}${l.order_id?' · 订单 #'+l.order_id:''}</span><span>${l.before_balance} → ${l.after_balance}</span></div></div>`).join('')||empty('🎟️','还没有饭票记录，请大厨补充一些吧。')}</div>`}
function passwordField(id, label, {creating=false, name='password'}={}) {
  const hint = creating && name==='password' ? '（至少 10 位）' : '';
  const fieldName = name==='confirm_password' ? '确认密码' : label;
  return `<label for="${id}">${label}${hint}</label>
    <div class="password-field">
      <input id="${id}" name="${name}" type="password" maxlength="128" ${creating?'minlength="10"':''}
        autocomplete="${creating?'new-password':'current-password'}" autocapitalize="none" autocorrect="off" spellcheck="false" required>
      <button type="button" class="password-toggle" data-action="toggle-password" data-field-name="${fieldName}"
        aria-controls="${id}" aria-label="显示${fieldName}" title="显示${fieldName}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/>
          <circle cx="12" cy="12" r="3"/><path class="password-slash" d="M3 3l18 18"/>
        </svg>
      </button>
    </div>`;
}

function togglePassword(button) {
  const input = document.getElementById(button.getAttribute('aria-controls'));
  const reveal = input.type === 'password';
  const {selectionStart, selectionEnd} = input;
  input.type = reveal ? 'text' : 'password';
  input.setSelectionRange(selectionStart, selectionEnd);
  button.title = (reveal ? '隐藏' : '显示') + button.dataset.fieldName;
  button.setAttribute('aria-label', button.title);
}

function login(join=new URLSearchParams(location.search).has('invite')) {
  root.innerHTML=`<main class="panel login"><div class="brand">家常<span>OUR FAMILY KITCHEN</span></div>
    <h1>${join?'一家人，一起吃饭。':'欢迎回家吃饭。'}</h1>
    <p>${join?'请为自己设置账号和昵称，两者都不能与已有成员重复。':'登录后，看看今天大厨准备了什么。'}</p>
    <form id="auth-form" data-join="${join}">
      ${join?`<label for="token">邀请码</label><input id="token" name="token" value="${esc(new URLSearchParams(location.search).get('invite')||'')}" required>
      <label for="nickname">你的昵称</label><input id="nickname" name="nickname" maxlength="30" autocomplete="nickname" required>`:''}
      <label for="username">账号</label><input id="username" name="username" maxlength="40" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required>
      ${passwordField('password', '密码', {creating:join})}
      ${join?'':'<button class="password-help" type="button" data-action="forgot-password">忘记密码？</button>'}
      <div class="inline-error" role="alert"></div><button class="full">${join?'加入家庭':'登录小饭馆'}</button>
    </form><button class="ghost full" data-action="auth-toggle" data-join="${!join}">${join?'已有账号？去登录':'收到邀请？加入家庭'}</button></main>`;
}
function passwordRecovery() {
  const username = root.querySelector('#username')?.value || '';
  root.innerHTML = `<main class="panel login recovery-panel">
    <div class="brand">家常<span>OUR FAMILY KITCHEN</span></div>
    <h1>找回密码</h1>
    <p>请联系家庭管理员，获取你账号的一次性重置码。重置码有效期为 15 分钟。</p>
    <form id="reset-form" method="post">
      <label for="recovery-username">账号</label>
      <input id="recovery-username" name="username" value="${esc(username)}" maxlength="40" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required>
      <label for="recovery-code">重置码</label>
      <input id="recovery-code" name="code" placeholder="输入管理员发来的 16 位重置码" maxlength="64" autocomplete="one-time-code" autocapitalize="characters" autocorrect="off" spellcheck="false" required>
      ${passwordField('recovery-password', '新密码', {creating:true})}
      ${passwordField('recovery-confirm', '再次输入新密码', {creating:true, name:'confirm_password'})}
      <p class="muted">重置后，已登录的设备需要使用新密码重新登录。</p>
      <div class="inline-error" role="alert"></div><button class="full" type="submit">设置新密码</button>
    </form><button class="ghost full" data-action="auth-toggle" data-join="false">返回登录</button>
  </main>`;
  root.querySelector(username ? '#recovery-code' : '#recovery-username').focus();
}

function requestResetCode(memberId) {
  const person = members.find(member=>member.id===memberId && member.role==='member');
  if (!person || user?.role!=='admin') return;
  show(dialogHead('重置密码')+`<div class="reset-dialog">
    <h3>${esc(person.nickname)} · ${esc(person.username)}</h3>
    <p>请先核实成员身份。生成后只把重置码私下发给本人，由本人设置新密码。</p>
    <p class="muted">重置码 15 分钟内有效。重新生成会使旧码失效，原密码在设置新密码前仍可使用。</p>
    <div class="inline-error" role="alert"></div>
    <button class="full" data-action="issue-reset" data-id="${person.id}">生成重置码</button>
  </div>`);
}

async function issueResetCode(button, memberId) {
  const panel = button.closest('.reset-dialog');
  button.disabled = true;
  try {
    const result = await api(`/admin/members/${memberId}/password-reset`, {method:'POST',body:{}});
    if (!modal.open || !panel.isConnected) return;
    const person = members.find(member=>member.id===memberId);
    const expiry = new Date(result.expires*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});
    panel.innerHTML = `<h3>${esc(person.nickname)} · ${esc(person.username)}</h3>
      <label for="reset-code">一次性重置码 · ${expiry} 到期</label>
      <input id="reset-code" value="${esc(result.code)}" readonly autocomplete="off" spellcheck="false">
      <button class="full" data-action="copy-reset">复制重置码</button>
      <p class="muted" role="status">请私发给本人。对方在登录页选择“忘记密码？”，输入账号和重置码后自行设置新密码。</p>
      <p class="muted">关闭后无法再次查看。输错 5 次或过期后需要重新生成。</p>`;
    modal.addEventListener('close', ()=>panel.replaceChildren(), {once:true});
  } catch (error) {
    panel.querySelector('.inline-error').textContent = error.message;
  }
}

async function copyResetCode(button) {
  const panel = button.closest('.reset-dialog');
  const field = panel.querySelector('#reset-code');
  const message = panel.querySelector('[role=status]');
  try {
    await navigator.clipboard.writeText(field.value);
    message.textContent = '重置码已复制，请私下发给这位成员。';
  } catch {
    field.focus();
    field.select();
    message.textContent = '请长按选中的重置码，手动复制。';
  }
}

function reconcileCart() {
  let changed = false;
  for (const [id,item] of Object.entries(cart)) {
    const dish = dishes.find(entry=>entry.id===Number(id));
    if (!dish?.active || !dish.stock) {
      delete cart[id];
      changed = true;
    } else {
      if (item.price!==dish.price || item.quantity>dish.stock) changed=true;
      item.price=dish.price;
      item.name=dish.name;
      item.quantity=Math.min(item.quantity,dish.stock);
    }
  }
  if (changed) {
    orderKey=null;
    toast('菜单已更新，请重新确认菜品数量和积分');
  }
}
async function load({target=page, orderPage, background=false}={}) {
  const version = ++loadVersion;
  const isCurrent = ()=>version===loadVersion && (!background || !modal.open);
  loading = true;
  try {
    const session = await api('/session');
    if (!isCurrent()) return false;
    if (session.user?.id !== user?.id || session.user?.role !== user?.role) {
      clearAccount();
      target = session.user?.role === 'admin' ? 'kitchen' : 'menu';
      orderPage = 1;
    }
    user = session.user;
    csrf = session.csrf;
    if (!user) {
      render();
      return false;
    }
    const nav = user.role === 'admin' ? adminNav : memberNav;
    if (!nav.some(([id])=>id===target)) target=nav[0][0];
    if (target==='menu' || target==='manage') {
      const result = await api('/dishes'+(target==='manage'?'?all=1':''));
      if (!isCurrent()) return false;
      dishes=result;
      if (target==='menu') reconcileCart();
    } else if (target==='orders' || target==='kitchen') {
      const requested = orderPage ?? (target===page ? orderList?.page : null) ?? 1;
      const result = await api(`/orders?page=${requested}${target==='kitchen'?'&all=1':''}`);
      if (!isCurrent()) return false;
      orderList=result;
      if (target==='kitchen') updatePending(result);
    } else if (target==='wallet' && user.role==='admin') {
      await loadBilling(isCurrent);
    } else if (target==='wallet') {
      const result = await api('/ledger');
      if (!isCurrent()) return false;
      ledger=result;
    } else if (target==='members' || target==='audit') {
      const [people,records] = await Promise.all([api('/admin/members'),api(target==='members'?'/admin/invites':'/admin/audit')]);
      if (!isCurrent()) return false;
      members=people;
      if (target==='members') invites=records;
      else audit=records;
    }
    if (!isCurrent()) return false;
    page=target;
    offline=false;
    render();
    return true;
  } finally {
    if (version===loadVersion) loading=false;
  }
}
function checkout(){show(dialogHead('这一餐，想好了？')+`<form id="checkout-form">${Object.values(cart).map(i=>`<div class="order-item row"><span>${esc(i.name)} × ${i.quantity}</span><span>${i.price*i.quantity} 饭票</span></div>`).join('')}<div class="panel row"><b>合计 ${money()} 饭票</b><span>结算后剩余 ${user.balance-money()}</span></div><label for="note">给大厨捎句话</label><textarea id="note" name="note" maxlength="300" placeholder="少放辣椒，今天想多吃一点…"></textarea><div class="inline-error" role="alert"></div><button class="full" ${user.balance<money()?'disabled':''}>${user.balance<money()?'饭票不足，请联系大厨':'确认下单'}</button><p class="muted">接单前可以取消，饭票会原路退回。</p></form>`);orderKey ||= crypto.randomUUID()}
function editDish(id){const d=dishes.find(d=>d.id===id)||{name:'',description:'',price:15,stock:5,active:1,image:'',emoji:'🍲',category:dishCategories.includes(manageCategory)?manageCategory:''};show(dialogHead(id?'编辑拿手菜':'添加一道拿手菜')+`<form id="dish-form" data-id="${id||''}"><label>菜名<input name="name" value="${esc(d.name)}" maxlength="60" required></label><label for="dish-category">菜品分类</label><select id="dish-category" name="category" required><option value="" disabled ${!dishCategories.includes(d.category)?'selected':''}>请选择分类</option>${dishCategories.map(c=>`<option value="${c}" ${d.category===c?'selected':''}>${c}${c==='大餐'?'（火锅等）':''}</option>`).join('')}</select><label>介绍<textarea name="description" maxlength="300">${esc(d.description)}</textarea></label><div class="form-grid"><label>积分单价<input name="price" type="number" min="1" max="10000" value="${d.price}" required></label><label>可售份数<input name="stock" type="number" min="0" max="10000" value="${d.stock}" required></label></div><div class="form-grid"><label>菜品图标<input name="emoji" maxlength="8" value="${esc(d.emoji)}" required></label><label>供应状态<select name="active"><option value="1" ${d.active?'selected':''}>上架</option><option value="0" ${!d.active?'selected':''}>下架</option></select></label></div><label>菜品照片（选填，最大 5 MB）<input type="file" name="file" accept="image/jpeg,image/png,image/webp"></label><input name="image" type="hidden" value="${esc(d.image)}"><input name="version" type="hidden" value="${d.version??0}"><p class="muted">不上传则保留原图；无照片时展示图标。</p><div class="inline-error" role="alert"></div><button class="full">保存菜品</button></form>`)}
root.addEventListener('pointerdown', event=>{
  const toggle = event.target.closest('.password-toggle');
  if (toggle && toggle.getAttribute('aria-controls') === document.activeElement.id) event.preventDefault();
});
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');
  if (!button || button.disabled) return;
  if (button.dataset.dishCategory) {
    if (button.dataset.scope==='manage') manageCategory=button.dataset.dishCategory;
    else menuCategory=button.dataset.dishCategory;
    render();
    root.querySelector(`[data-dish-category="${button.dataset.dishCategory}"]`).focus({preventScroll:true});
    return;
  }
  if (button.dataset.auditFilter) {
    auditFilter=button.dataset.auditFilter;
    render();
    root.querySelector(`[data-audit-filter="${auditFilter}"]`).focus({preventScroll:true});
    return;
  }
  const action=button.dataset.action, id=Number(button.dataset.id);
  try {
    if (button.dataset.page) {
      await load({target:button.dataset.page,orderPage:1});
      return;
    }
    if (!action) return;
    if (action==='close') modal.close();
    if (action==='auth-toggle') login(button.dataset.join==='true');
    if (action==='toggle-password') togglePassword(button);
    if (action==='forgot-password') passwordRecovery();
    if (action==='reset-member') requestResetCode(id);
    if (action==='issue-reset') await issueResetCode(button, id);
    if (action==='copy-reset') await copyResetCode(button);
    if (action==='logout') {
      button.disabled=true;
      await api('/logout',{method:'POST',body:{}});
      clearAccount();
      await load();
    }
    if (action==='refresh') await load();
    if (action==='plus'||action==='minus') {
      const dish=dishes.find(entry=>entry.id===id);
      orderKey=null;
      if (action==='plus') {
        cart[id]||={id,name:dish.name,price:dish.price,quantity:0};
        cart[id].quantity++;
      } else if (--cart[id].quantity<=0) delete cart[id];
      render();
    }
    if (action==='checkout') checkout();
    if (action==='edit-dish') editDish(id);
    if (action==='status') {
      const target=button.dataset.status;
      if (['cancelled','rejected'].includes(target)) {
        const pending=orderList.orders.find(order=>order.id===id).status==='pending';
        show(dialogHead(labels[target]+'订单')+`<form id="status-form" data-id="${id}" data-status="${target}"><p>饭票会全额退回。${pending?'可售份数会恢复。':'已经接单的份数不会自动恢复。'}</p><label>处理原因<textarea name="reason" maxlength="200" ${page==='kitchen'?'required':''}></textarea></label><div class="inline-error" role="alert"></div><button class="danger full">确认${labels[target]}</button></form>`);
      } else {
        button.disabled=true;
        await api(`/orders/${id}/status`,{method:'POST',body:{status:target}});
        if (button.isConnected) await load();
        toast('订单已更新');
      }
    }
    if (action==='points') {
      pointKey=crypto.randomUUID();
      const member=members.find(person=>person.id===id);
      show(dialogHead('调整饭票 · '+esc(member.nickname))+`<form id="points-form" data-id="${id}"><p>当前余额 ${member.balance} 饭票</p><label>变动数量<input name="delta" type="number" min="-100000" max="100000" placeholder="发放填正数，扣回填负数" required></label><label>原因<input name="reason" maxlength="200" placeholder="例如：本周饭票、洗碗奖励" required></label><div class="inline-error" role="alert"></div><button class="full">确认调整</button></form>`);
    }
    if (action==='member-ledger') {
      const rows=await api('/ledger?user_id='+id);
      if (button.isConnected) show(dialogHead(esc(members.find(person=>person.id===id).nickname)+' · 积分明细')+ledgerHTML(rows));
    }
    if (action==='member-orders') await showMemberOrders(id);
    if (action==='invite') {
      button.disabled=true;
      const invite=await api('/admin/invites',{method:'POST',body:{}});
      if (!button.isConnected || !await load()) return;
      show(dialogHead('邀请家人和朋友')+`<p>把邀请码或邀请链接发给对方。每个码限一人加入，有效期 7 天；邀请多人请分别生成。</p><label>邀请码<input class="invite-code" id="invite-code" value="${esc(invite.token)}" readonly></label><button class="full" data-action="copy-code" data-code="${esc(invite.token)}">复制邀请码</button><p class="muted">对方打开网站，点击“收到邀请？加入家庭”，填写邀请码、昵称、账号和密码即可加入。</p><label>邀请链接</label><div class="link">${esc(location.origin+'/?invite='+invite.token)}</div><button class="ghost full" data-action="copy-link" data-code="${esc(invite.token)}">复制邀请链接</button><p class="muted">当前若使用 127.0.0.1 或 localhost，链接仅能在本机打开；给家人使用需先部署到可访问的服务器。</p>`);
    }
    if (action==='copy-code'||action==='copy-link') {
      const value=action==='copy-code'?button.dataset.code:location.origin+'/?invite='+button.dataset.code;
      try {
        await navigator.clipboard.writeText(value);
        toast(action==='copy-code'?'邀请码已复制':'邀请链接已复制');
      } catch (error) {
        show(dialogHead('请长按或选中复制')+`<input value="${esc(value)}" readonly aria-label="待复制内容">`);
      }
    }
    if (action==='revoke-invite') {
      button.disabled=true;
      await api('/admin/invites/'+encodeURIComponent(button.dataset.token)+'/revoke',{method:'POST',body:{}});
      await load();
      toast('邀请码已停用');
    }
    if (action==='sound') {
      sound ||= new (window.AudioContext||window.webkitAudioContext)();
      await sound.resume();
      beep();
      toast('声音提醒已开启，请保持页面打开');
    }
  } catch (error) {
    toast(error.message);
  } finally {
    if (button.isConnected) button.disabled=false;
  }
});
function beep(){if(!sound)return;const osc=sound.createOscillator(),gain=sound.createGain();osc.connect(gain);gain.connect(sound.destination);osc.frequency.value=660;gain.gain.setValueAtTime(.08,sound.currentTime);gain.gain.exponentialRampToValueAtTime(.001,sound.currentTime+.5);osc.start();osc.stop(sound.currentTime+.5)}
document.addEventListener('submit',async event=>{
  const form=event.target;
  if (form.dataset.billingForm) return;
  event.preventDefault();
  const submit=form.querySelector('button[type="submit"],button:not([type])');
  const errorBox=form.querySelector('.inline-error');
  const fields=Object.fromEntries(new FormData(form));
  if (submit?.disabled) return;
  if (submit) submit.disabled=true;
  if (errorBox) errorBox.textContent='';
  try {
    if (form.id==='reset-form') {
      if (fields.password!==fields.confirm_password) throw new Error('两次输入的密码不一致，请重新核对');
      await api('/password-reset',{method:'POST',body:{username:fields.username,code:fields.code,password:fields.password}});
      if (!form.isConnected) return;
      history.replaceState({},'',location.pathname);
      login(false);
      root.querySelector('#username').value = fields.username.trim();
      root.querySelector('#password').focus();
      toast('密码已更新，请使用新密码登录');
      return;
    }
    if (form.id==='auth-form') {
      await api(form.dataset.join==='true'?'/join':'/login',{method:'POST',body:fields});
      history.replaceState({},'',location.pathname);
      await load();
    }
    if (form.id==='checkout-form') {
      await api('/orders',{method:'POST',body:{request_key:orderKey,note:fields.note,items:Object.values(cart).map(({id,price,quantity})=>({id,price,quantity}))}});
      cart={};
      orderKey=null;
      modal.close();
      await load({target:'orders',orderPage:1});
      toast('下单成功，等大厨接单吧！');
    }
    if (form.id==='dish-form') {
      let image=fields.image;
      if (fields.file.size) {
        const upload=new FormData();
        upload.append('file',fields.file);
        image=(await api('/admin/upload',{method:'POST',body:upload})).url;
      }
      const version=form.dataset.id?{id:Number(form.dataset.id),version:Number(fields.version)}:{};
      await api('/admin/dishes',{method:'POST',body:{...version,name:fields.name,category:fields.category,description:fields.description,price:Number(fields.price),stock:Number(fields.stock),active:Number(fields.active),emoji:fields.emoji,image}});
      modal.close();
      await load();
      toast('菜单已保存');
    }
    if (form.id==='points-form') {
      await api('/admin/points',{method:'POST',body:{user_id:Number(form.dataset.id),delta:Number(fields.delta),reason:fields.reason,request_key:pointKey}});
      modal.close();
      await load();
      toast('饭票已更新');
    }
    if (form.id==='status-form') {
      await api(`/orders/${form.dataset.id}/status`,{method:'POST',body:{status:form.dataset.status,reason:fields.reason}});
      modal.close();
      await load();
      toast('订单已更新');
    }
  } catch (error) {
    if (errorBox?.isConnected && (modal.open||form.id==='auth-form'||form.id==='reset-form')) errorBox.textContent=error.message;
    else toast(error.message);
  } finally {
    if (submit) submit.disabled=false;
  }
});
setInterval(async()=>{
  if (!user || polling || loading || document.hidden) return;
  polling=true;
  try {
    if (user.role==='admin' && (page!=='kitchen' || modal.open)) {
      const version=loadVersion;
      const summary=await api('/admin/orders/pending');
      if (version!==loadVersion) return;
      updatePending(summary);
    }
    if (!modal.open && ['orders','kitchen','wallet'].includes(page)) await load({background:true});
  } catch (error) {
    if (user && !loading && !modal.open) {
      offline=true;
      render();
    }
  } finally {
    polling=false;
  }
},10000);
load().catch(err=>{root.innerHTML=empty('📡','暂时无法连接服务，请刷新页面重试。');toast(err.message)});
