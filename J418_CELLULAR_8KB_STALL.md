# J418 iPad macOS 蜂窝数据 `~8 KB (TX+RX)` 断流问题排查说明文档

> 更新时间：2026-12-30  
> 目标设备：A12Z iPad Pro 11-inch (`J418AP` / `iPad8,10`，Intel ICE19 LTE 基带)  
> 系统版本：macOS 27.3.1 (`26C91`)  
> 本地工作树：`/Users/admin/Projects/macOSOniPad/.claude/worktrees/j418-cellular`（分支 `research/j418-cellular`）

---

## 0. 最新结论（2026-12-30 17:30）

**基带处于“未激活”状态，这是断流的首要嫌疑。未激活已实测确认；“未激活导致约 8 KB 限额”是推断，要等票据发下去之后不再断流才算证实。**

实测与代码依据：

- 发 `CsiIceSecActivationRegisterReq`（`0x40`: u8 = 1）后，基带回 `CsiIceSecActivationRegisterIndCb`，`activation_state_t1` 先是 2，SIM 就绪后为 **1**；`hacktivation_state_t6=0`、`activation_mode_t18=0`、`manifest_result_t23=2`，无 `failure_reason`。断流前后这些值不变。
- 原始值含义：2=`kNotReady`、3=`kError`、4=`kMax`（驱动库 `0x1001B5198` 的名称表）。CommCenter `0x10163DBDC` 只在该值为 **0** 时写 `ActivationState = true`；值为 1 时（`0x10163E0D0`）把状态置为 2，即 `kCTPostponementStatusReady`（可激活、尚未激活）。
- iPadOS 的做法：CommCenter 从激活记录取 `ActivationTicket`（base64，Apple 为本机签发），用 `CsiIceSecActivationTicketSetReq`（u16 长度 + 2048 字节缓冲）发给基带验证。我们的守护进程此前完全没有这一步。
- 与现象吻合：限额是全局的、TX+RX 合计、跨 PDN/IP/APN，只有重启基带才清零，断流时没有任何错误指示。

票据在哪里：

- 在 iPadOS 的 Data 卷（`disk1s2`）。经用户同意尝试只读挂载，**失败**：`AKS unwrap_media_key_from_class returned 0xe00002bc`。该卷由安全隔区的密钥加密，macOS 下解不开，不要再试。
- macOS 已挂载的各卷上没有票据。`firmware/bbticket.der` 是固件签名票据，不是激活票据。

守护进程已补上这段流程：`status` 新增 `modem_activation`；把 base64 解码后的票据放到 `/private/var/db/j418-cellular/activation_ticket`（root，0600），重启守护进程即会发送。日志以 `activate` 开头，状态变为 `activated` 即成功，然后重做第 2 节的实验 5。

本轮排除的项：

- `DataPathSetupReq`：非 5G 分支里 CommCenter 也只填 `0x40/0x48/0x50`，与我们一致。
- `IceApStatusReq`：字段实为 `screen_status_t2`(0x40: ON 0/DIM 1/OFF 2)、`sleep_status_t3`(0x48: SLEEP 0/AWAKE 1)。原代码命名写反，但连网时发出的值恰好正确，不是断流原因；睡眠时会误报 DIM，已修。
- `IBICallPsSecurityStatusReq`：断流前后回应相同。

调试手段：`make ../out/shims/basebandd CC="clang -DJ418_PROBE"` 构建带 `probe <Message>Req offset:size=value … ? offset:size …` 控制命令的版本。控制 socket 是 0666，正式版不要带这个开关。

---

## 1. 问题现象（核心阻塞）

在关闭 Wi-Fi、仅使用蜂窝数据 (`pdp_ip0`) 上网时，网页打不开：连接初期能正常收发少量数据，但**每次重启 `basebandd`（重新引导 ICE19 基带）后，只要 `pdp_ip0` 上累计 `TX + RX ≈ 8 KB`（约 `8,192 B`），数据通路就会永久断流**：

- 断流后：`pdp_ip0` 上层持续发出 TX 包（`Obytes` / `Opkts` 递增），但 **RX 彻底归零**（`Ibytes` / `Ipkts` 纹丝不动，`ping` 100% 丢包）。
- **仅靠重启 `basebandd`**（`launchctl kickstart -k system/com.macosonipad.basebandd`，会关闭 `AppleBasebandUserClient` 和 `AppleIPAppenderUserClient` 并重启 ICE19 基带）可以恢复；恢复后再次传输满 ~8 KB (`TX+RX`) 必现断流。
- **之前测试未发现的原因**：此前只做过少量 `ping`（几百字节）和 `curl https://captive.apple.com/hotspot-detect.html`（正文 68 B），总流量刚好卡在 ~8 KB 阈值以下。

---

## 2. 完整实测证据（10 组受控实验，100% 确定复现）

> 说明：每次 `basebandd` 重启连网后，`pdp_ip0` 会先收到固定初始化流量（经 `tcpdump` 实测初始化 RX 为 **536 B / 7 个 IPv6 RA/NA 包**，初始化 TX 约 350–450 B，合计初始化 `TX+RX ≈ 900–950 B`）。

| # | 测试流量（每次均在 fresh `basebandd` 重启后立即执行） | 测试阶段 TX | 测试阶段 RX | 含初始化累计 `TX+RX` | 结果 |
|---|---|---|---|---|---|
| 1 | `2×84B` ping + `curl -4 https://www.baidu.com` | ~750 B | `64B + 6,620B` (单次 6 包突发) | **~8.3 KB** | 收到 ServerHello+Cert 突发后立即卡死，ClientKeyExchange 重传 6 次无回应，后续 ping 100% 丢包 |
| 2 | `10×84B` ping + `5×1328B` ping | `3,496 B` | `3,496 B` | **~7.9 KB** | 第 2 个 1328B ping 成功，第 3 个 (`+2,656 B`) 起永久卡死 |
| 3 | `40×84B` ping + `10×528B` ping | `3,888 B` | `3,888 B` | **~8.7 KB** | 第 1 个 528B ping 成功，第 2 个 (`+1,056 B`) 起永久卡死 |
| 4 | `80×84B` ping | `3,780 B` (45 包) | `3,780 B` (45 包) | **~8.5 KB** | **精确到第 45 个成功，第 46 个起永久卡死** |
| 5 | `60×84B` ping（重复验证） | `3,780 B` (45 包) | `3,780 B` (45 包) | **~8.5 KB** | **再次精确在第 45 个成功，第 46 个起永久卡死** |
| 6 | `60×56B` `ping6` + `2×84B` `ping4` + `1×64B` | `3,592 B` (63 包) | `3,592 B` (63 包) | **~8.1 KB** | 69 包时存活，多收发 1 个 64B 包后永久卡死 |
| 7 | `12×528B` ping（IPv4+IPv6 双栈） | `3,696 B` (7 包) | `3,696 B` (7 包) | **~8.3 KB** | **精确第 7 个成功，第 8 个起永久卡死** |
| 8 | `12×528B` ping（**纯 IPv4**, `ip_family=1`） | `3,696 B` (7 包) | `3,696 B` (7 包) | **~8.3 KB** | **与双栈完全一致：第 7 个成功，第 8 个起永久卡死** |
| 9 | **单向 TX UDP 测试**：6×1000B UDP (`218.4.4.4:9`，0 RX) → ping → 再发 20×1000B UDP → ping | 先 `6.3 KB` / 后 `26.9 KB` | `168 B` (2 ping) | 先 **~7.4 KB** / 后 **~27.6 KB** | **6 KB TX 后 ping 正常 (`29ms`)；再发 20 KB TX（0 RX）后 ping 100% 断流！** |
| 10 | **单向 TX 精确步进测试**：每步发 `1×1000B` UDP (`+1028B TX`) + `1×84B` ping | 第 6 步：`6,672 B` | 第 6 步：`504 B` | 第 6 步 **~8,112 B**；第 7 步 **~9,140 B** | **第 1–6 步全部 ping 成功 (`25–69ms`)；第 7 步 (`+1028B UDP`) 立刻断流，确认 ping 100% 丢包！** |

### 关键结论（已证伪与已证实）

- **已证实**：触发条件是**双向累计 `TX + RX ≈ 8 KB`（约 8,192 B）**。
- **已排除**：
  1. ❌ **不是单纯 RX 队列/环耗尽**：实验 9、10 中测试阶段 RX 仅 504 B，靠单向 UDP TX 就直接触发断流。
  2. ❌ **不是单纯 TX 队列/环耗尽**：实验 1 (`curl`) 中 TX 仅 ~750 B，靠 RX 6.6 KB 突发也直接触发断流。
  3. ❌ **不是包数上限**：70 个小包存活，14 个 528B 包和 19 个 1328B 包均卡死。
  4. ❌ **不是单包大小 / MTU 问题**：84B 小 ping 第 46 个也会死。
  5. ❌ **不是 IPv6 特有**：纯 IPv4 (`ip_family=1`) 表现完全相同。
  6. ❌ **不是时间超时**：实验 10 在连网后约 1 秒内步进到 8 KB 即死；此前发 6 KB 后停顿也存活。
  7. ❌ **不是单个 PDN / CID / IP / APN 问题**：在 `ctnet` (`cid=0`, `10.58.190.253`) 断流后，**不重启 `basebandd`** 直接通过控制 socket 切换 APN 为 `ctlte`，成功建立**全新 PDN (`cid=31`) 并拿到全新 IP (`10.53.35.108`)**，依然 0 RX。
  8. ❌ **不是控制面 / ARI / PCIe 整体挂死**：
     - 断流期间 ARI 控制通道完全正常（`set-apn`、模式查询均正常响应）。
     - 非 ADAM 管道（`AppleConvergedIPCSkywalkInterface`）经 `IOReport` 验证已稳定传输数十 MB（`3,827 × 4096B` + `110,749 × 512B`）无卡顿。
  9. ❌ **不是 Skywalk TX 队列堵死或丢包**：
     - 断流期间发 5 个 ping：`skywalkctl interface` 显示 `pdp_ip0` 的 `TxCopyMbuf` 正常 `+5`，`TxDropEnqueueAQM` (`+0`) 和 `Drop` (`+0`) 均无增长。
     - 断流期间发 2 个 ping 的 `IOReport` 差值显示：
       - `TX Submission Queue | Doorbell Path Pkt Cnt`: **`+2`**
       - `TX Completion Queue | Pkt Cnt`: **`+2`**（**说明 PCIe 硬件/ICE19 确实 DMA 读走了 UL 包并回写了完成环！**）
       - `baseband-pcie 0` MSI 中断：**`+6`**
       - `RX Submission Queue | Queue ID 0`: `Queue State = 0`, `Capacity = 1088`, `Packet Count = 64`, `Dequeued Packets = 1023`（1023 个 2048B RX buffer 空闲挂在硬件上，0 分配错误/耗尽）
       - **`RX Completion Queue | I/F pdp_ip0 | Pkt Cnt`: 彻底冻结 (`+0`)**。
  10. ❌ **断流瞬间基带没有发送任何 ARI Indication**：
      - 检查 `log show` 覆盖实验 10 断流全时段（`16:34:45`–`16:35:45`），在 `16:34:46.113` `DataPathSetup` 完成后，基带未向 `basebandd` 推送任何 `SuspendInd` / `CallStoppedInd` / `LQM` / 错误 indication。

---

## 3. 内核与用户态已逆向信息汇总

### 3.1 内核态（`out/boot/macos27.3.1-j418-cellular/kernelcache.raw`）

相关 kext `__TEXT_EXEC` 地址：
- `com.apple.driver.AppleBasebandI19`: `0xfffffff008653430`, `sz=0x1adc4`
- `com.apple.driver.AppleConvergedIPCBBControl`: `0xfffffff00868b140`, `sz=0x693e4`
- `com.apple.driver.AppleIPAppender`: `0xfffffff008c0c780`, `sz=0x5ab0`
- `com.apple.driver.IOACIPCFamily`: `0xfffffff009706f10`, `sz=0x57e48`

已确认的内核配置与逻辑：
- **`AppleConvergedIPCICEBBControl` (`RTIDevice`)**：
  - `memory_pool = (512, 4096, 16384)`
  - `completion_ring`: `global=Yes, count=128, msi_mod_time=1, doorbell={time=1000, threshold=80}, msi_mod_bytes=0xffffffffffffffff`
  - `adam` 接口绑定 `pipes=(2,3)` -> `RTIPipe` index 3 (`UL`: `count=512, doorbell={time=2000, threshold=80}`), index 4 (`DL`: `count=1024, doorbell={time=4500, threshold=80}`)
- **`AppleConvergedIPCPDPManager` (`constants.ice19`)**：
  - `max_packet_size=2048, rx_pool_capacity=1088, rx_slot_count=1024, rx_slot_size=2048, rx_segment_size=65536, tx_pool_capacity=576, tx_slot_count=512, tx_slot_size=2048, tx_segment_size=65536, max_rx_tput=1500000000, direct_interface_count=0`
- **`AppleConvergedIPCPDPADAM` (`0xfffffff0086e8264..0xfffffff0086ec800`)**：
  - `0xfffffff0086e833c` (`len 0x998`): DL/RX 完成回调，解析 `'ADHG'` (16B 数据头)、`'CMDH'` (命令 2, 4, 5=XOFF/XON, 6, 7)、`'FCHT'`。内部无 4KB/8KB 限制。
  - `0xfffffff0086e94dc`: 定时器回调，队列长度变化超 `10000` (`-0x2710`) 时发送 `'QLHT'` (`0x48544c51`, 24B)。
  - `0xfffffff0086ea9a4`: `'CMDH'` 发送函数（支持 cmd `1, 3, 5(noop), 6, 8`）。
  - `0xfffffff0086eb228`: 读取 `soft_flow_control_enable_write_bytes`（plist 默认 `112500`）和 `soft_flow_control_disable_write_bytes`（plist 默认 `45000`），远大于 8 KB。
- **`AppleIPAppender` (`0xfffffff008c0c780`, 仅 23 KB)**：
  - 扫描全部立即数，出现的 `#0x2000` (8192) 和 `#0x1000` 位于 `0xfffffff008c0e740..0xfffffff008c0e938`，对应 `AppleIPOpenPortsList`（65536 端口位图 = 8192 B），不是流量计数。

### 3.2 用户态 `j418_basebandd.c` 与 iPadOS `CommCenter` 对比线索

当前守护进程源码：
- [j418_basebandd.c](file:///Users/admin/Projects/macOSOniPad/.claude/worktrees/j418-cellular/source/shims/j418_basebandd.c)
- [j418_sc.m](file:///Users/admin/Projects/macOSOniPad/.claude/worktrees/j418-cellular/source/shims/j418_sc.m)

目前 `j418_basebandd.c` 在连网流程中只做了最小集 ARI + PDPHelper 调用：
1. 启动时：`send_ap_status(false, true)` (`ARI_IBINetIceApStatusReq_SDK`), `send_cellular_switch(true)` (`ARI_IBINetIceCellularSwitchStatusReq_SDK`), `CsiModeSetReq(1)`, `IBINetAttachReq_V1`。
2. 拨号：`ARI_IBICallPsStartDataCallReq_SDK`（只填了部分 TLV：`0x40=0`, `0x48=apn`, `0x60=ip_type`, `0x68=1`, `0x80=1`, `0xc0=1`, `0xd8=1`, `0x118=auth`, `0x198=0`）。
3. 收到 `ActivateStatusInd` 后：`ARI_IBICallPsDataPathSetupReq_SDK`（仅填了 `0x40=0`, `0x48=cid`, `0x50=0`）。
4. 随后调用 `ApplePDPHelperInterface`：`blockPDPTraffic(0, false)`、`activateLowPowerPDPThrottle(false)`、`enableLowPowerPDPThrottle(false)`、`setRATConfig(2)`。

**已发现的 `CommCenter` / `libCommCenterKCommandDrivers.dylib` 差异点（尚未逐一验证）**：
- `libCommCenterKCommandDrivers.dylib` 中相关关键函数（尚未反编译完整体）：
  - `IBIDataContextDriver::startDataCall` (`0x250c0c2c4`)
  - `IBIDataContextDriver::associateDataPath` (`0x250c02aa8`)
  - `IBIDataCommandDriver::handleBasebandOn_sync` (`0x250c8758c`)
  - `IBIDataCommandDriver::requestInitialState_sync` (`0x250c88ac4`)
  - `IBIDataCommandDriver::updateCellularDataStatusInfo_sync` (`0x250c925c8`) — 注意它用的是 `ARI_IBINetCellularSwitchStatusReq_SDK`，而我们用了 `ARI_IBINetIceCellularSwitchStatusReq_SDK`！
  - `IBIActivationCommandDriver` — 调用了 `ARI_CsiIceSecActivationRegisterReq_SDK` 等初始化注册消息。
  - 其余未调用的 `IBICallPs` / `IBINet` 消息：`ARI_IBICallPsSecurityStatusReq_SDK`、`ARI_IBICallPsPdnStats_SDK`、`ARI_IBICallPsServiceTypeUpdateReq_SDK`、`ARI_IBINetIceFdStatusReq_SDK`、`ARI_IBICallPsDataTransferTimeReq_SDK`、`ARI_IBICallPsLqmRegisterReq_SDK` 等。
- iPadOS 原生 `CommCenter` 对 `ApplePDPHelperInterface` 的导入列表：
  - `getInstance`, `setRATConfig`, `setDormancyInterval`, `restartDormancyCheck`, `addFlow`, `removeFlow`, `setLinkQualityMetric`, `reportLinkThroughput`, `getOpenPortsExt`, `getKeepaliveOffloadFrames`, `getTimeAdjustment`, `registerHandlerInternal`（注意 `CommCenter` 并没有调用 `blockPDPTraffic`——但我们此前若不调用 `blockPDPTraffic(0, false)` 则完全无法发包）。

---

## 4. 建议优先排查方向（按定位效率排序）

### 方向 A（最快定性：判断卡死发生在 UL、DL 还是基带内部）
1. **外网抓包 / 探针验证断流后 TX 是否真正发到运营商网络**：
   - 在断流后通过 `pdp_ip0` 向可控公网服务器（或带抓包的外部端点）发 UDP/TCP 包，确认这些包是否到达公网。
   - 若公网**收不到** → 100% 是**本机内核或 ICE19 基带在 UL/基带侧丢弃或停发**（且由于 PCIe TX Completion Queue 正常 +2，若是 ICE19 丢弃则必在 ICE19 固件内部）。
   - 若公网**收得到且回了包** → 丢包发生在 **DL（基带 DL -> ADAM DL pipe -> 主机）**。
2. **用 `ARI_IBICallPsPdnStats_SDK`（或 `AT` 管道）直接问 ICE19 基带自身统计**：
   - 在 8 KB 前后分别查基带统计的 UL/DL 字节数与包数、bearer/flow-control 状态，一眼看清基带认为自己收发了多少字节。

### 方向 B（二分离：内核 `pdp_ip0` / `AppleIPAppender` vs 全局 `ADAM` / `ICE19`）
1. **在 `pdp_ip0` 卡死后不重启 `basebandd`，将新/现有 CID 绑定到 `pdp_ip1`**（`DataPathSetup(cid, 1)` + `unblock(1)`）：
   - 如果 `pdp_ip1` 又能跑 8 KB → 问题在**单接口层**（`AppleConvergedIPCPDPInterface` / `AppleIPAppender` / Skywalk）。
   - 如果 `pdp_ip1` 也是 0 RX → 问题在**全局层**（`ADAM` 管道或 ICE19 固件全局状态）。
2. **不重启 ICE19，仅关闭并重新打开 `AppleIPAppenderUserClient` / 调整 `ApplePDPHelperInterface` 调用**：
   - 测试去掉 `pdpSetRatConfig(inst, 2)`、核对 `AppleIPAppenderIPCRAType` 枚举值、核对 `setDormancyInterval` / `enable` / `ipcInterfaceConfig` 的作用。

### 方向 C（直接对比 iPadOS `CommCenter` 的真实初始化与数据通路流程）
反编译 `libCommCenterKCommandDrivers.dylib`（3.7 MB，建议按偏好拖回本地用本地 IDA 9.4 `idat`/`idasql` 分析，避免远程卡顿）中的以下 5 个函数，与 `j418_basebandd.c` 逐字段对比：
1. `IBIDataContextDriver::startDataCall` (`0x250c0c2c4`) — 核对 `StartDataCallReq` 每个 TLV 字段。
2. `IBIDataContextDriver::associateDataPath` (`0x250c02aa8`) — 核对 `DataPathSetupReq` 除 `0x40/0x48/0x50` 外是否还设置了其他必选字段（如模式、filter、pipe/queue 参数）。
3. `IBIDataCommandDriver::handleBasebandOn_sync` (`0x250c8758c`) 与 `updateCellularDataStatusInfo_sync` (`0x250c925c8`) — 核对 `CellularSwitchStatusReq`、`IceApStatusReq`（尤其要核对 `sleep`/`screen_on` 字段偏移和极性是否写反，防止把基带置入休眠/省电截流模式！）。
4. `IBIActivationCommandDriver` — 确认 ICE19 是否因缺少该初始化握手流程而触发 ~8 KB 数据限额。
5. 核对 `j418_basebandd.c` 中 `boot()` 传入的 `DebugArgs = "-l 0xffffffff -v 0 -N"` 是否触发了基带侧调试模式/缓冲行为，或对比 iPadOS `CommCenter` / `BBUpdater` 的真实 boot 参数。

### 方向 D（对比 macOS 内核驱动 vs iPadOS 内核驱动）
- 对比 `out/boot/macos27.3.1-j418-cellular/kernelcache.raw` 与 iPadOS 固件内 `AppleConvergedIPCBBControl` / `IOACIPCFamily` / `AppleBasebandI19` / `AppleIPAppender` 的 Info.plist 及 `ADAM` / `RTI` 关键逻辑（例如 `completion_ring`、`ADAM` DL/UL doorbell、`AppleConvergedIPCPDPADAM` write/read 完成回收逻辑，确认是否存在 `8192` 字节级信用/缓冲未归还的问题）。

---

## 5. 顺带发现的次要问题（主阻塞解决后一并修复）

1. **DNS 发布丢失 (`j418_sc.m`)**：`configd` 的 `IPConfiguration` 在 `MANUAL pdp_ip0` 发布时会清掉 `State:/Network/Service/J418-CELLULAR-PDP0-SERVICE-0001/DNS`。当前能解析 DNS 是因为 `Setup:/.../DNS` 里残留了此前手动 `networksetup` 的值；新装环境需要修复 `j418_sc.m` 确保运营商下发的 DNS 稳定生效。
2. **IPv6 link-local 地址堆积 (`j418_sc.m`)**：多次重连后 `pdp_ip0` 上残留十几个旧的 `fe80::18f5:...` 地址，`j418_if_configure_down` 应清理旧地址。

---

## 6. 环境、路径与操作规范（供协作智能体直接上手）

### 本地路径（当前工作机）
- 代码工作树：`/Users/admin/Projects/macOSOniPad/.claude/worktrees/j418-cellular`（分支 `research/j418-cellular`）
- 主要源码：
  - `source/shims/j418_basebandd.c`
  - `source/shims/j418_sc.m`
  - `source/shims/CellularControl/CellularControlApp.swift`（UI 已验收提交 `70202ee`，勿动）
- 注意：`git push origin` 目前因上游仓库权限返回 HTTP 403，改动先本地提交即可。

### RachelBook 远程执行与 iPad 连接规范
- 中继工具：`~/.claude/shared/ighostvt-relay/igx`（底层 CLI：`/Applications/iGhostVT.app/Contents/MacOS/ighostvt-cli`）。
- **严格要求：禁止每次命令都 `igx open` / `igx close`！** （注意：该会话由多个智能体共用，命令会互相拼接；并行工作时各自 `open` 一个会话并用 `-s` 全程复用。）直接调用 `~/.claude/shared/ighostvt-relay/igx -H RachelBook script <secs> <script>` 或 `run <secs> '<cmd>'`，`igx` 会自动复用 `~/.local/state/igx/RachelBook.sid` 中持久化的**单个**终端会话（当前会话 ID 见该文件）。
- 在 RachelBook 上通过 SSH 访问真机 iPad：`ssh root@192.168.1.150`。
- **操作约定**：
  - **严禁远程关闭 iPad 的 `en0` Wi-Fi**（SSH 依赖 `192.168.1.150`）。
  - 严禁修改/写入 RachelBook 上只读挂载的 iPadOS 卷 `/Volumes/RaveC24C101...`。
  - 仅定位并修复用户态守护进程及配置逻辑，不改动内核镜像。
  - 严禁在文档/提交中泄露真实设备标识（IMEI、ICCID、SNUM、UUID）。

### RachelBook 关键文件位置
- 工程目录：`~/Codelab/macOSOniPad/source`
- macOS J418 cellular 内核：`~/Codelab/macOSOniPad/source/out/boot/macos27.3.1-j418-cellular/kernelcache.raw`
- 提取的 CommCenter 驱动库：`~/Codelab/macOSOniPad/source/scratch/o8/analysis/System/Library/Frameworks/CoreTelephony.framework/Support/libCommCenterKCommandDrivers.dylib`（3.7 MB，建议用 `igx get` 拖回本地用 IDA 9.4 分析）
- 挂载的 iPadOS 根文件系统：`/Volumes/RaveC24C101.J317J318J320J321J417J418J420J421OS/`（内含完整 `CommCenter` 等二进制）
- iPad 端运行日志与控制接口：
  - 日志：`/private/var/db/j418-cellular/run.log`
  - LaunchDaemon：`system/com.macosonipad.basebandd`
  - 控制 socket：`/var/run/j418_basebandd.sock`（支持 `status | enable | disable | toggle | reconnect | set-apn ... | mode | setmode ... | attach`）
