# 首次上机会话 · 结果

2026-12-29 23:33 至 23:50，按[计划](session-01.md)执行了第 1 至 5 步。第 6 步没有执行。基带全程断电，没有挂载或卸载任何卷，没有把设备上任何文件的内容带出来。

**结论**　两个离线结论被推翻，一个风险是新发现的。macOS 自带的基带类型判断在这台设备上答的是“没有基带”，原因是 macOS 版的库把机型写死成通用 Mac，[第八轮](offline-08.md)的判断错了。NVM 文件在基带数据卷的 `bbfs` 子目录里，文件清单与[第七轮](offline-07.md)列的不同。另外 macOS 把基带数据卷自动挂成了可写，并且已经在上面建了两个目录。

## 环境

- 连接：从 RachelBook 用密钥登录 `root@iPad.local`，主机由 Bonjour 发现。没有用中继配对。
- 设备：J418AP，macOS 27.3.1（26C91），默认内核，开机约一小时。
- 本地构建的 arm64e 程序可以直接运行。

## 各步结果

| 步骤 | 结果 | 判定 |
|---|---|---|
| 1 身份 | `hw.model` J418AP，`hw.targettype` J418，`hw.product` iPad8,10，系统 26C91 | 通过 |
| 2 管理通道 | SSH 往返正常，数据卷可用空间充足 | 通过 |
| 3 清点脚本 | 33 行，四节齐全，返回 0 | 通过，内容见下 |
| 4 探针 `services` | `AppleIPAppender` 1，其余六类 0 | 通过，与默认内核的预期一致 |
| 5 探针 `radio` | 产品 32770，基带类型 0，厂商 0，`capabilities::radio::ice` 0 | 失败，预期类型为 8 |
| 6 库加载测试 | 未执行，等用户同意 | |

## 基带类型判断

MobileGestalt 在这台设备上答的是对的：`HWModelStr` 为 J418AP，`ProductType` 为 iPad8,10。`DeviceClass` 答的是 Mac。

问题在 macOS 版的 `libTelephonyUtilDynamic`。它的机型初始化函数 0x10002af48 不查 MobileGestalt，只记一条日志“Detected a Mac64”，然后把机型写死成一个通用型号。解析函数 0x100024e38 对这个型号的结果就是产品 32770、基带类型 0。普通 Mac 上跑同一个探针得到的也是 32770。

[第八轮](offline-08.md)比对了两个系统的映射表和解析函数，两者确实相同，但没有读初始化函数，把型号来源误记成了相同。

后果：

- 搬来的上电库在创建控制器时先问基带类型，会报“Device not supported”。
- macOS 版的 `libTelephonyCapabilities` 建立在同一个判断上，所有能力查询都会按“没有基带”回答。固件加载库有 247 处调用这两类查询。

所以这两个库也必须用 iPadOS 的版本，搬运清单从 22 个变成 24 个。它们在 macOS 上位于共享缓存里，磁盘上的同名副本能不能盖过缓存里的那份，需要在设备上试；不行的话要改副本的安装名并改写其余库的引用。

## 清点结果

卷的挂载情况：

| 卷 | 状态 |
|---|---|
| iPadOS 系统卷 | 挂载在 `/Volumes/System`，只读，已封印 |
| 基带数据卷 | 挂载在 `/Volumes/Baseband Data`，可写 |
| iPadOS 的 Preboot、Hardware、xART、Data、User | 未挂载 |
| 一个临时挂载点 `/Volumes/tmp-mount-…` | 不是本会话挂的，没有找到持有它的进程，没有动 |

- **固件和票据**：没有看到。它们在 iPadOS 的 Preboot 卷上，该卷未挂载。macOS 的默认路径 `/usr/local/standalone/firmware/Baseband` 不存在。
- **工厂数据**：没有看到。四个候选路径都不存在，Hardware 卷未挂载。
- **NVM**：在基带数据卷的 `bbfs` 目录下，三个文件：`static.nvm` 1,576,864 字节，`dynamic.nvm` 413,852 字节，`mrc.dat` 1,024 字节。没有 `calib.nvm`、`prov.nvm`、`bbpac.der`。前两个文件的修改时间早于本次 macOS 开机一分钟，是 iPadOS 关机时写的。
- **设备树**：`baseband` 节点存在，一个。只列了属性名，没有读值。

`bbfs` 这一层与[第十二轮](offline-12.md)的说法冲突。那一轮认为库里写死的 `bbfs` 路径属于另一个基带系列，ICE 不走。守护进程的 `--nvm` 检查按文件直接放在目录下写的，要改。

## 基带数据卷被写入

macOS 把基带数据卷自动挂成了可写。卷的根目录下有两个 macOS 建的目录：`.fseventsd` 建于本次开机后 19 分钟，`.Trashes` 建于当天 04:03 的另一次开机。`bbfs` 里的文件没有被 macOS 改过。

这不是本会话造成的，但它违反路线图里“不向 iPadOS 的卷写入”的约束。应当在暂存阶段让这个卷不自动挂载，或者只读挂载。本会话没有卸载或重新挂载它。

## 追加：只读挂载 Preboot 和 Hardware

用户同意后，同一天稍晚做的。把 iPadOS 的 Preboot 卷和 Hardware 卷各自只读挂到数据卷上的临时目录，列文件名和大小，然后卸载。挂载表前后都是 8 行。没有读任何文件的内容。

**固件和票据都在。** 目录是 Preboot 卷上的 `<启动清单哈希>/usr/local/standalone/firmware/Baseband/ICE19`，与[第八轮](offline-08.md)算出的位置一致。共 11 个文件：

| 文件 | 字节 | 与基线更新包里同名文件的大小 |
|---|---|---|
| `SYS_SW.elf` | 59,342,502 | 相同 |
| `upc.elf` | 19,323,736 | 相同 |
| `RFFW.elf` | 17,699,644 | 相同 |
| `bbcfg.bin` | 1,803,204 | 相同 |
| `TPCU.elf` | 1,128,882 | 相同 |
| `legacy_rat_fw.elf` | 609,180 | 相同 |
| `ant_cfg_data.elf` | 518,064 | 相同 |
| `psi_ram2.bin` | 405,628 | 相同 |
| `ebl.bin` | 147,456 | 相同 |
| `custpack.elf` | 384 | 相同 |
| `bbticket.der` | 1,368 | 更新包里没有 |

十个镜像的大小与 24C101 更新包 `ICE19.Release.bbfw` 里的逐个相同，这与用户报告的固件版本 8.00.00 相符。大小相同不等于内容相同，内容没有比。

设备上只有 `psi_ram2.bin`，没有 `psi_ram.bin`。更新包里两个都有，另有两个 `restorepsi`。守护进程的检查列的是 `psi_ram.bin`，要改；加载库按什么选这两个文件没有读。

同一个卷上还有 iPadOS 的主处理器票据，工厂数据的校验要用它（[第七轮](offline-07.md)）。

**工厂数据都在。** 目录是 Hardware 卷上的 `FactoryData/System/Library/Caches/com.apple.factorydata`，36 个文件。只统计了类别：

- 基带相关的有两类：`bbcl` 一个，1,730,353 字节；`bbpv` 一个，2,840 字节。
- 没有 `bbpc`、`bbst`、`bbdy`。[第七轮](offline-07.md)说加载库要取校准、配置、PAC 三份，这里只对得上两类，第三份从哪来要重新读。
- 另有 `seal`、`scrt`、`trustobject` 等校验用的条目。

**一处遮蔽失误。** 清点命令的输出里有一个文件名带着 14 位的芯片标识，遮蔽规则只遮 16 位以上的十六进制串，所以它原样出现在了终端输出和 RachelBook 上保存的清单里。保存的清单已经改掉，文档和提交里没有它。[清点脚本](../../source/tools/j418_inventory.sh)的规则已改成遮 10 位以上。

## 本会话留下和删掉的东西

- 设备：在数据卷的 `/private/var/tmp` 下建过一个临时目录，放探针和清点脚本，另放过一个只打印三个 MobileGestalt 机型字符串的小程序。都已删除。追加步骤的脚本和两个挂载点目录也已删除。
- RachelBook：`source/scratch/o8/session01/` 下留有清点和探针的输出，UUID 已遮掉；同目录旁有一个本会话专用的 SSH 主机密钥文件。都在忽略目录里。

计划之外多做的只读操作：列卷名和挂载状态，列设备树 `baseband` 节点的属性名，读 MobileGestalt 的三个机型字符串，读 `bbfs` 下文件的修改时间。

## 下一步

1. 离线：把 iPadOS 的 `libTelephonyUtilDynamic` 和 `libTelephonyCapabilities` 加进搬运清单并重跑结构校验；读 ICE 的 NVM 路径怎样带上 `bbfs`，改守护进程的检查。
2. 离线：读加载库怎样在 `psi_ram.bin` 和 `psi_ram2.bin` 之间选，读它取哪几类工厂数据。
3. 需要用户决定：是否执行库加载测试；基带数据卷的可写挂载怎么处理。
