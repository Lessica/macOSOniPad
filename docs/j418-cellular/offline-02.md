# 第二轮 · 配套材料与 J418 原始驱动

2026-12-29，分支基线 `7597cd6`。接续[第一轮](offline-01.md)。未连接设备。

## 本地保存与核对

三份原包存放在项目根目录下的 `source/scratch/ipsw/`。这些大文件不进入 Git，重新克隆仓库不会带回原包，请保留此目录。旧的 `.part` 和 `.full.part` 保持原样，不能作为构建输入。已合并的临时分段已清理。

| 材料 | 字节数 | 验证 |
|---|---:|---|
| iPadOS 27.3.1 24C101 | 11,096,291,352 | 全 ZIP CRC、BuildManifest、iPad8,10 |
| macOS 27.3.1 26C91 | 25,731,481,818 | 全 ZIP CRC、BuildManifest |
| KDK 26C91 | 1,258,823,475 | hdiutil verify 通过 |

来源为[项目版本表](../../source/profiles/releases.json)的 macos27.3.1 配置。下载后重新读取三份文件，结果与[本地 SHA-256 清单](SHA256SUMS)一致。清单用于检测后续文件变化，不代表苹果公布的哈希。从仓库根目录复核可运行以下命令。

```bash
(cd source/scratch/ipsw && shasum -a 256 -c ../../../docs/j418-cellular/SHA256SUMS)
source/.venv/bin/python -B source/tools/j418_inventory.py
```

项目虚拟环境用 Python 3.13.17，capstone 5.0.9、pyserial 3.5、pyusb 1.3.1，pip check 通过。KDK 在 `source/scratch/kdk_26C91/` 解包，未安装到系统。已将原始 J418 设备树、共享内核、iBoot 和部分固件及 Mac trustcache 等分析输入提取到 `source/scratch/fw/`。22G100 备用引导文件、符号映射与 macvdmtool 仍未就绪。没有构建或验证可启动镜像。

## 目标版本的直接证据

24C101 的升级和抹除两类 BuildIdentity 均显示 J418 与 J417 共用 kernelcache.release.ipad8b。J418 使用独立的 DeviceTree.j418ap，另列 Firmware/ICE19-8.00.00.Release.bbfw。J417 的两个对应条目没有 BasebandFirmware。只查了固件引用，未写入任何基带。

用项目的 FilesetKernel 读取原始内核的 __PRELINK_INFO，核对 IOKitPersonalities。AppleBasebandI19 对应 IOPlatformDevice 和 baseband,i19。AppleConvergedIPCBBControl 的注册项包括 AppleConvergedPCIICEBB（匹配 baseband-pcie 或 pci8086,7660）、AppleConvergedIPCICEBBControl、AppleConvergedIPCPDPManager 和 AppleCellularDataPlaneInt1。后续应同时核对驱动包和这些实际类名。注册项存在不能证明加载成功。

按[分配器](../../source/patcher/kextport.py#L1681)将每段起点向上、终点向下取整至 4096 字节，尚未扣补丁区间。

| 原始驱动 | __TEXT 字节 | 可计入只读池 KiB | __TEXT_EXEC 字节 | 可计入执行池 KiB |
|---|---:|---:|---:|---:|
| AppleBasebandI19 | 24,569 | 20 | 110,020 | 104 |
| AppleConvergedIPCBBControl | 69,246 | 64 | 431,076 | 416 |

合计 84 KiB 只读、520 KiB 可执行。此处修正早先按注释估算的 524 KiB。不能把 54 KiB 固定补丁预算再加一次。尚需用基线和候选布局对照求实际缺口。下一步核实目标系统的控制服务与库选择，仍不需要设备重启。
