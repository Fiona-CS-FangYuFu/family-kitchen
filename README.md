# 家常 · 家庭小饭馆

给家人用的手机点餐网页。大厨发布菜单、发放饭票，家人用饭票下单，大厨接单做饭。不接入在线支付；支持线下微信转账后手动确认收款，按 1 饭票 = 1 元记账。

第一版本地功能已实现：邀请注册和登录、菜品图片上传与管理、购物车、饭票下单、订单流转及取消退票、成员饭票管理、积分流水、管理操作记录，以及打开页面时的新订单轮询和可选声音提醒。

## 本地运行

建议使用 Python 3.11 或更高版本。当前也在 macOS Python 3.9.6 环境完成测试。

```bash
cd /Users/ffy/Projects/family-kitchen
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/flask --app app:create_app create-admin
.venv/bin/flask --app app:create_app seed-menu
.venv/bin/python app.py
```

访问 http://127.0.0.1:8000 。管理员密码至少 10 位，初始化命令会交互输入，不会提供公开默认密码。`seed-menu` 可选，只添加四道示例菜，不添加用户或饭票。

管理员进入“家庭成员 → 生成邀请码”，可以复制 12 位邀请码或邀请链接。对方打开网站，点击“收到邀请？加入家庭”，填写邀请码、昵称、账号和密码即可加入。每个码限一人使用，7 天有效；邀请多人时分别生成。管理员可以在“邀请码记录”查看使用状态或停用未使用的邀请码。

成员加入后余额为 0。管理员在对应成员卡片里用“调整饭票”发放或扣回积分，用“查看订单”查看该成员全部订单，用“积分明细”查看该成员流水。厨房订单仍可查看和处理所有成员订单。

菜品支持 **荤菜、素菜、饮料、汤类、大餐** 五个分类，火锅等聚餐菜品可以放在“大餐”。在管理菜单添加或编辑时选择分类；菜单和管理页都能按分类筛选，切换分类不会清空购物车。旧版无法判断分类的菜品保留在“未分类”，管理员编辑时选择正确分类即可。

## 管理员每日账本

管理员进入“我的饭票”，按日期查看当天总收益、确认收款、确认退款和各成员账单。按 **1 饭票 = 1 元** 折算；收到对方微信转账后，点击对应成员“标为已支付”，核对订单和金额再确认。确认只记录所列订单，新订单仍未支付，不会再次扣除饭票。普通成员的“我的饭票”保留个人余额和流水。

- 当天消费饭票与应收：按北京时间的下单日期统计，取消或拒绝的订单不计入。
- 当天总收益：当天确认收到的现金减当天确认退回的现金，未扣食材等成本，不是净利润。补收以前的账计入实际确认收款日。
- 已收款订单取消后，饭票自动退回，现金显示待退款；通过微信退还后，在账单明细中确认现金退款。
- 支持查看历史日期、订单明细、收款时间、备注和操作记录。每笔订单一次结清，暂不支持单笔订单分次收款、现金自动转账或撤销已确认的收款记录。

应用默认仅监听本机。家人的手机无法通过手机上的 `127.0.0.1` 访问你的电脑；正式共享需要部署服务器并配置域名和 HTTPS。

## 测试

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/browser_test.py
```

如果电脑已有 Google Chrome，可以跳过浏览器下载：

```bash
BROWSER_CHANNEL=chrome .venv/bin/python scripts/browser_test.py
```

浏览器测试使用临时数据库和临时账号，不修改实际家庭数据。它验证邀请加入、图片上传、发票、手机下单、厨房接单完成、取消退款和流水，并将页面截图保存到 `artifacts/`。

### 多成员压测与只读对账

```bash
.venv/bin/python scripts/stability_test.py --members 50 --concurrency 16 --rounds 4 --output artifacts/stability-50.json
BROWSER_CHANNEL=chrome .venv/bin/python scripts/stability_test.py --members 100 --concurrency 32 --rounds 5 --soak-seconds 60 --browser --output artifacts/stability-100.json
.venv/bin/python scripts/check_consistency.py --output artifacts/local-consistency.json
```

压测只对自身创建的临时数据库和临时 Gunicorn 服务发送请求，不接受线上服务地址。只读对账默认检查本地 `data/kitchen.sqlite3`，不会自动修复或改动业务数据。多成员压测结果、耗时、发现的问题与限制见 [稳定性与数据一致性测试报告](docs/稳定性与数据一致性测试报告.md)。

## 技术与文件

- 后端：Flask，SQLite WAL，事务中校验余额、库存与订单状态。
- 前端：原生 HTML/CSS/JavaScript，手机自适应，无前端构建步骤或第三方 CDN。
- 认证：框架 PBKDF2 密码哈希、带签名的 HttpOnly 会话 Cookie、CSRF 校验。
- 数据：默认 `data/kitchen.sqlite3` 和 `data/uploads/`，不提交到 Git。
- 积分调整和创建订单使用操作标识防重；取消退票使用事务和状态校验防重。
- `requirements.txt` 固定直接运行依赖；`requirements.lock.txt` 记录本地测试环境的完整依赖版本。

详见 [需求说明](docs/需求说明.md)、[部署与备份](docs/部署与备份.md) 和 [测试记录](docs/测试记录.md)。

## 当前边界

尚未部署到实际服务器。新订单每 10 秒轮询；声音需要主动点击开启，页面关闭、手机锁屏或浏览器后台时不保证提醒。第一版不包含密码找回、账号禁用、部分退款、多家庭、预约用餐及自动家务任务。当前菜单按可售份数手动维护，不按日期自动重置。
