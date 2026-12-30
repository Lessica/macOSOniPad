# 第四轮 · 基带数据、诊断版容量和被动采集

2026-12-29，基于 `e2f499b`，仅使用本机 24C101 镜像、26C91 KDK 和模拟数据。原始 IPSW、DMG 和设备均未修改。实验记录见[台账](ledger.md)。

**结论**　暂不引导。诊断版通过了尺寸试算，但仍没有可供实机测试的链接结果。首次诊断应只记录硬件和接口状态。现有证据不足以把 iPadOS 基带服务直接接到真实的 Baseband Data 卷上。

## O2　固件与持久化路径

[复核结果](storage.json)来自 J418 原始设备树、临时生成的分卷设备树、两份 iPadOS 分析卷和原始 IPSW。临时模型只使用示例卷名，结束即丢弃。它不能代替现有设备的实时挂载表。

| 位置 | 观察 | 可以得出的结论 |
|---|---|---|
| 原始设备树 | baseband-vol 为角色 128，挂载点 /private/var/wireless/baseband_data，模式 rw | 原生配置预期有独立可写卷 |
| 项目分卷模型 | 保留 baseband,i19，只留下 system、preboot、data、vm 四个卷条目 | 基带硬件节点与基带数据卷的保留情况不同 |
| 先前实机快照 | /Volumes/Baseband Data | 不足以证明原生路径指向同一卷。先前快照还见到 baseband-vol，需核对当时实际启动的设备树与本地模型是否一致 |
| 系统更新目录 | /usr/standalone/update/ICE19.Release.bbfw 与 IPSW 中 ICE19-8.00.00.Release.bbfw 逐字节一致，42,560,691 字节 | 能定位更新包，不能据此认定每次开机都需要写入它 |
| iPadOS 只读 OS 镜像 | 存在原生数据挂载目录，未找到 /usr/standalone/firmware/Baseband 目录 | 空目录和固件包都不能证明运行时的卷、覆盖层或固件路径已准备好 |

libBBUpdaterDynamic 包含原生路径、bbfs 子目录和目录属主修改失败提示。libBasebandManagerICE 含挂载点、固件路径和收到基带响应的日志字符串，并直接依赖 MobileActivation、libBBUpdaterDynamic 和 libTelephonyBasebandDynamic。不能据字符串断定某条路径一定执行，也不能排除写入。无论服务名是否带有“更新”，首轮均不运行这些 iPadOS 组件，不重定向真实卷、不更改其所有权、不操作 SIM 或固件。

两个驱动的声明依赖中未发现名称含 SEP 的项。用户态依赖 MobileActivation 和 AppleKeyStore 的事实仍不足以断定基带能在 AP-only 启动环境下初始化。SEP、设备配置、实际固件来源及数据卷写入时点保持未判定。

## O3　诊断配置的余量

[预算明细](budget.json)以省略 smbfs、保留两个基带驱动及 AppleStockholmControl 的 38 项配置为假设。未修改实际构建列表。根据源码中静态常量逐项向上取整至 4 KiB，模拟从 ApplePearlSEPDriver 候选区一次性扣减，再运行现有顺序的首次适应递减装箱。统计已扣除只读数据溢出到执行区的占用。

| 案例 | 原始预算 KiB | 对齐后扣减 KiB | 最终剩余 KiB |
|---|---:|---:|---:|
| 不扣补丁 | 0 | 0 | 144 |
| 7 项固定预留全部启用 | 54 | 60 | 84 |
| 再计 3 项备用预留 | 76.5 | 84 | 60 |

各项同时启用、独立取整偏保守，集中扣减则可能低估实际碎片。未计调试热更新与软重启，未做实际放置、链接、分支距离验证和重启。60 KiB 只对表中模型成立。保留原始驱动还需要确认没有其他代码写入其区段。

| 原生 kext | 直接声明依赖 | 递归可达的不同依赖 | 与诊断版候选回收项重叠 |
|---|---:|---:|---:|
| AppleBasebandI19 | 10 | 31 | 0 |
| AppleConvergedIPCBBControl | 11 | 12 | 0 |

两条依赖链中每项都有预链接元数据。该检查只覆盖 OSBundleLibraries，不覆盖 IOKit 动态匹配、运行时查找和其他消费者。

## O4　为首次会话准备的采集器

[只读脚本](../../source/tools/j418_observe.sh)本轮只运行了模拟输入。默认在目标机本地查询型号、已加载驱动、IOService 类、PCIe、接口名和挂载点。不会发起 SSH、写日志、切换网络、读取 SIM 标识、重启服务或触发引导。采集结果仅输出预定义字段。执行时由主机控制会话超时。

- 型号不符或无法确认时退出。命令失败或结果缺少基本格式时输出 unknown。
- loaded 与 service 分别表示驱动包和类名出现。服务类出现不证明已可通信。未把 IODeviceTree 占位项或蓝牙用的 AppleConvergedPCI 计为蜂窝 PCIe。
- 两个挂载路径单独记录。只检查列出的挂载点，未跟随符号链接，也不确认卷身份、可写性或所有权。
- pdp_ip 接口出现并不证明 LTE 可用。首次会话保留 Wi-Fi 和 SSH，不做联网切换试验。

**下一步**　优先验证离线候选布局与原始基带区段、注册信息的隔离。若准备补测在线基线，可先在现有会话运行被动采集；这一步不需要重启。若实际设备树或卷布局与模型不一致，先厘清差异，再评估任何服务启动。

## 复核

前两条命令无需镜像挂载。最后一条需要先将 24C101 OS 和 SystemOS 只读挂载到 source/scratch/o2 下的 ipad_24C101、ipad_24C101_sysos。本轮已卸载。

```bash
source/.venv/bin/python -B -m unittest discover -s source/tests
source/.venv/bin/python -B source/tools/j418_budget.py
source/.venv/bin/python -B source/tools/j418_storage.py source/scratch/o2
```
