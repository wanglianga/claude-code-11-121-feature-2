#!/usr/bin/env bash
# 离线检票包端到端演练（针对干净的第 2 场次 perf_id=2）
# 前置：后端已在 127.0.0.1:8000 运行（python -m app.seed --reset 后 uvicorn 启动）
set -uo pipefail
B=http://127.0.0.1:8000
P=2
EAST=GATE-EAST
WEST=GATE-WEST
pass=0; fail=0
check(){ if [ "$1" = "$2" ]; then echo "  ✅ $3 ($1)"; pass=$((pass+1)); else echo "  ❌ $3 期望[$2] 实际[$1]"; fail=$((fail+1)); fi; }
jget(){ echo "$1" | jq -r "$2"; }

post(){ curl -s -X POST "$B$1" -H 'Content-Type: application/json' ${2:+-d "$2"}; }

echo "== 0. 健康检查与终端就绪 =="
curl -s "$B/health" >/dev/null || { echo "后端未运行"; exit 1; }
nterm=$(curl -s "$B/offline/terminals" | jq 'length')
check "$nterm" "2" "预置东门/西门两个终端"
curl -s "$B/offline/public-key" | jq -r '.algorithm' | grep -q Ed25519 \
  && { echo "  ✅ 终端内置 Ed25519 验证公钥（私钥仅在签发端）"; pass=$((pass+1)); } \
  || { echo "  ❌ 验证公钥缺失"; fail=$((fail+1)); }

buy_order(){ # $1=座位ids JSON  $2=客户名 -> 输出 "orderid paymentno"
  local hold pay
  hold=$(post /orders/hold "{\"performance_id\":$P,\"seat_ids\":$1,\"customer_name\":\"$2\"}")
  local oid; oid=$(jget "$hold" .id)
  pay=$(post /payments/submit "{\"order_id\":$oid}")
  local pno; pno=$(jget "$pay" .payment_no)
  post "/payments/receipts/$pno/succeed" '{"note":"模拟成功"}' >/dev/null
  echo "$oid $pno"
}

echo "== 1. 准备已支付订单（D1,D2 两张票）= =="
read -r OID PNO <<< "$(buy_order '[25,26]' '离线T1观众')"
T1=$(curl -s "$B/orders/$OID" | jq -r '.tickets[0].ticket_code')
T2=$(curl -s "$B/orders/$OID" | jq -r '.tickets[1].ticket_code')
echo "  订单 $OID，票 T1=$T1 T2=$T2"

PKG=$(post /offline/packages/issue \
  "{\"terminal_code\":\"$EAST\",\"performance_id\":$P,\"order_id\":$OID,\"ttl_minutes\":30}")
PKGNO=$(jget "$PKG" .package_no)
check "$(jget "$PKG" .signature_ok)" "true" "东门票包签发并通过 Ed25519 验签"
check "$(jget "$PKG" .generation)" "1" "首个离线代次为 1"

echo "== 2. 固定票权门：T1 归东门，观众到西门，只能引导回原门 =="
# 先让两终端都联网
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":false}" >/dev/null
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":false}" >/dev/null
west=$(post /offline/scan \
  "{\"terminal_code\":\"$WEST\",\"ticket_code\":\"$T1\",\"performance_id\":$P}")
check "$(jget "$west" .allowed)" "false" "西门无权放行东门票权"
check "$(jget "$west" .guidance)" "return_to_origin_gate" "西门给出回原门引导"
check "$(jget "$west" .origin_gate)" "东门" "引导目标为东门"
east=$(post /offline/scan \
  "{\"terminal_code\":\"$EAST\",\"ticket_code\":\"$T1\",\"performance_id\":$P}")
check "$(jget "$east" .allowed)" "true" "观众回到东门后放行"
check "$(jget "$east" .network)" "online" "东门联网走中央检票"

echo "== 3. 发起整组票权移交（东门 → 西门），未封存必须等待 =="
TRF=$(post /offline/transfers/request \
  "{\"source_terminal\":\"$EAST\",\"target_terminal\":\"$WEST\",\"performance_id\":$P,\"reason\":\"观众到西门\"}")
TRFID=$(jget "$TRF" .id)
check "$(jget "$TRF" .status)" "requested" "移交单已发起，等待封存"
code=$(curl -s -o /tmp/trf.json -w "%{http_code}" -X POST "$B/offline/transfers/$TRFID/issue")
check "$code" "409" "未封存即启用被签发端拒绝（必须等待）"
waits=$(curl -s "$B/offline/transfers" | jq -r ".[]|select(.id==$TRFID).waiting_rounds")
[ "$waits" -ge 1 ] && { echo "  ✅ 已记录办理等待轮次 $waits"; pass=$((pass+1)); } || { echo "  ❌ 等待轮次未记录"; fail=$((fail+1)); }

echo "== 4. 东门断网封存（源端失联场景），同步前中央不放票权 =="
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":true}" >/dev/null
seal=$(post /offline/seal "{\"terminal_code\":\"$EAST\",\"package_no\":\"$PKGNO\"}")
check "$(jget "$seal" .central_updated)" "false" "断网封存仅落终端本地"
code=$(curl -s -o /tmp/trf2.json -w "%{http_code}" -X POST "$B/offline/transfers/$TRFID/issue")
check "$code" "409" "封存未同步、源端失联时目标包仍不得启用"
# 恢复联网并同步，封存记录到达中央
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":false}" >/dev/null
sync=$(post /offline/sync "{\"terminal_code\":\"$EAST\"}")
check "$(jget "$sync" .accepted_max_seq)" "1" "东门同步：本地封存序号 1 被采信"
trf2=$(curl -s "$B/offline/transfers" | jq -r ".[]|select(.id==$TRFID).status")
check "$trf2" "sealed" "中央确认源票包封存"

echo "== 5. 签发端核验通过，西门目标包启用 =="
issued=$(post /offline/transfers/$TRFID/issue)
check "$(jget "$issued" .status)" "issued" "目标票包启用"
# T1 已在东门入场，仅未使用的 T2 进入目标包
check "$(jget "$issued" .ticket_count)" "1" "仅未使用票 T2 移交（T1 已入场不移交）"
rounds=$(jget "$issued" .rounds)
[ "$rounds" -ge 2 ] && { echo "  ✅ 移交轮次 $rounds（含等待与启用节点）"; pass=$((pass+1)); } || { echo "  ❌ 轮次异常 $rounds"; fail=$((fail+1)); }

echo "== 6. 西门断网放行 T2；东门同票不得再放行（无两份权利）= ="
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":true}" >/dev/null
ok=$(post /offline/scan \
  "{\"terminal_code\":\"$WEST\",\"ticket_code\":\"$T2\",\"performance_id\":$P}")
check "$(jget "$ok" .allowed)" "true" "西门离线放行移交票 T2"
check "$(jget "$ok" .network)" "offline" "断网无逐票联网往返"
dup=$(post /offline/scan \
  "{\"terminal_code\":\"$WEST\",\"ticket_code\":\"$T2\",\"performance_id\":$P}")
check "$(jget "$dup" .already_checked)" "true" "同票重复扫返回本地原事实"
check "$(jget "$dup" .local_seq)" "$(jget "$ok" .local_seq)" "重复扫不产生新序号"
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":true}" >/dev/null
denied=$(post /offline/scan \
  "{\"terminal_code\":\"$EAST\",\"ticket_code\":\"$T2\",\"performance_id\":$P}")
check "$(jget "$denied" .allowed)" "false" "东门已封存，不能就同票再放行"

echo "== 7. 付款截图/伪造码不得通行，进入异常队列 =="
shot=$(post /offline/scan \
  "{\"terminal_code\":\"$WEST\",\"ticket_code\":\"PAY-SCREENSHOT-X\",\"performance_id\":$P}")
check "$(jget "$shot" .allowed)" "false" "付款截图码被拒"
nexc=$(curl -s "$B/offline/local/$WEST" | jq '[.exceptions[]|select(.kind=="not_in_package")]|length')
[ "$nexc" -ge 1 ] && { echo "  ✅ 异常队列记录非票包票码 $nexc 条"; pass=$((pass+1)); } || { echo "  ❌ 异常未入队"; fail=$((fail+1)); }

echo "== 8. 票包过期：本地时钟越过有效期后拒绝离线放行 =="
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":false}" >/dev/null
read -r OID2 _ <<< "$(buy_order '[27,28]' '过期演示')"
T3=$(curl -s "$B/orders/$OID2" | jq -r '.tickets[0].ticket_code')
post /offline/packages/issue \
  "{\"terminal_code\":\"$WEST\",\"performance_id\":$P,\"order_id\":$OID2,\"ttl_minutes\":30}" >/dev/null
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":true}" >/dev/null
post /offline/local-clock/advance "{\"terminal_code\":\"$WEST\",\"minutes\":31}" >/dev/null
exp=$(post /offline/scan \
  "{\"terminal_code\":\"$WEST\",\"ticket_code\":\"$T3\",\"performance_id\":$P}")
check "$(jget "$exp" .allowed)" "false" "票包过期不可离线放行"
check "$(curl -s "$B/offline/local/$WEST" | jq '[.exceptions[]|select(.kind=="package_expired")]|length')" "1" "过期事件入异常队列"

echo "== 9. 旧代次包恢复：续发新一代后旧代次本地立即退场 =="
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":false}" >/dev/null
g1=$(post /offline/packages/issue \
  "{\"terminal_code\":\"$WEST\",\"performance_id\":$P,\"order_id\":$OID2,\"ttl_minutes\":30}")
GEN1=$(jget "$g1" .generation)
g2=$(post /offline/packages/issue \
  "{\"terminal_code\":\"$WEST\",\"performance_id\":$P,\"order_id\":$OID2,\"ttl_minutes\":120}")
GEN2=$(jget "$g2" .generation)
[ "$GEN2" -gt "$GEN1" ] && { echo "  ✅ 续发代次递增（$GEN1 → $GEN2）"; pass=$((pass+1)); } || { echo "  ❌ 代次未递增"; fail=$((fail+1)); }
oldstatus=$(curl -s "$B/offline/local/$WEST" | jq -r ".packages[]|select(.generation==$GEN1).status")
check "$oldstatus" "superseded" "旧代次本地包标记取代，重启后也不放行"

echo "== 10. 恢复同步：单调序号上传，重传只计一次 =="
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":false}" >/dev/null
rep=$(post /offline/sync "{\"terminal_code\":\"$WEST\"}")
echo "  同步报告：$(echo "$rep" | jq -c '{transmitted,duplicates,accepted_max_seq,cleared_local_records}')"
[ "$(jget "$rep" .accepted_max_seq)" -ge 1 ] && { echo "  ✅ 离线检入/封存已落中央账"; pass=$((pass+1)); } || { echo "  ❌ 同步未采信"; fail=$((fail+1)); }
# 再同步一次（模拟重传），不应产生重复检入
rep2=$(post /offline/sync "{\"terminal_code\":\"$WEST\"}")
check "$(jget "$rep2" .duplicates)" "0" "已清理记录不再重传；中央检入唯一"

echo "== 11. 退款碰到离线票包：先回收票权、核入场，再财务办结 =="
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":false}" >/dev/null
read -r OID3 PNO3 <<< "$(buy_order '[29,30]' '退款守护')"
T4=$(curl -s "$B/orders/$OID3" | jq -r '.tickets[0].ticket_code')
post /offline/packages/issue \
  "{\"terminal_code\":\"$EAST\",\"performance_id\":$P,\"order_id\":$OID3}" >/dev/null
guard=$(post "/payments/receipts/$PNO3/cancel" '{"note":"申请退款"}')
check "$(jget "$guard" .refund_guard.status)" "holding" "退款进入守护，停止新下载、等待回收"
# 退款待办尚未生成，财务无项可办
nrf=$(curl -s "$B/payments/refunds" | jq "[.[]|select(.order_id==$OID3)]|length")
check "$nrf" "0" "票权回收前不生成财务退款待办"
# 新下载被拒
code=$(curl -s -o /tmp/g.json -w "%{http_code}" -X POST "$B/offline/packages/issue" \
  -H 'Content-Type: application/json' -d "{\"terminal_code\":\"$EAST\",\"performance_id\":$P,\"order_id\":$OID3}")
check "$code" "409" "守护期间停止新的离线票包下载"
# 东门离线放行一张（本地记录未同步），再封存
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":true}" >/dev/null
post /offline/scan "{\"terminal_code\":\"$EAST\",\"ticket_code\":\"$T4\",\"performance_id\":$P}" >/dev/null
gno=$(curl -s "$B/offline/local/$EAST" | jq -r '.packages[]|select(.status=="active").package_no')
post /offline/seal "{\"terminal_code\":\"$EAST\",\"package_no\":\"$gno\"}" >/dev/null
holding=$(curl -s "$B/offline/refund-guards" | jq -r ".[]|select(.order_id==$OID3).status")
check "$holding" "holding" "本地封存未同步前仍等待票权回收"
post /offline/mode "{\"terminal_code\":\"$EAST\",\"offline\":false}" >/dev/null
post /offline/sync "{\"terminal_code\":\"$EAST\"}" >/dev/null
ready=$(curl -s "$B/offline/refund-guards" | jq -r ".[]|select(.order_id==$OID3).status")
check "$ready" "ready" "票权回收并核入场事实后守护转可退款"
note=$(curl -s "$B/offline/refund-guards" | jq -r ".[]|select(.order_id==$OID3).note")
echo "  入场核验：$note"
rid=$(curl -s "$B/payments/refunds" | jq -r ".[]|select(.order_id==$OID3).id")
done=$(post "/payments/refunds/$rid/process")
check "$(jget "$done" .status)" "done" "财务显式办结退款（与入口进度分离）"
rev=$(curl -s "$B/orders/$OID3" | jq -r '.tickets[0].revoked')
check "$rev" "true" "退款办结后票才停用"
gdone=$(curl -s "$B/offline/refund-guards" | jq -r ".[]|select(.order_id==$OID3).status")
check "$gdone" "done" "守护随财务办结关闭"

echo "== 12. 终端重启：本地票包/记录/异常持久化 =="
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":true}" >/dev/null
before=$(curl -s "$B/offline/local/$WEST" | jq '{p:(.packages|length),r:(.local_records|length)}')
restart=$(post /offline/restart "{\"terminal_code\":\"$WEST\"}")
echo "  重启后：$(echo "$restart" | jq -c '{packages,local_records,exceptions}')"
[ "$(jget "$restart" .packages)" -ge 1 ] && { echo "  ✅ 重启后本地数据完整保留"; pass=$((pass+1)); } || { echo "  ❌ 重启丢数据"; fail=$((fail+1)); }
post /offline/mode "{\"terminal_code\":\"$WEST\",\"offline\":false}" >/dev/null

# 复位模拟时钟，避免影响手动操作
post /clock/reset '{}' >/dev/null
echo
echo "离线检票 e2e：通过 $pass 项，失败 $fail 项"
exit $fail
