# 第十一轮 · 数据面收尾与上机探针

2026-12-29，基于 `64dbc0f`。只读分析加一个新工具。没有运行任何搬来的库，没有接触 iPad。

**结论**　离线能读的主干已经读完，剩下的未知都要上机才能回答：macOS 用户态把这台设备认成什么基带，22 个库在这套 macOS 里能不能加载。为此写了一个[探针](../../source/shims/j418_modem_probe.c)，三个模式都不上电。

## 数据面收尾

| 问题 | 结果 | 依据 |
|---|---|---|
| `AppleIPAppender` 的用户客户端有哪些调用 | 二十多个，都是 QoS 头、流映射、休眠间隔、链路质量、唤醒缓冲这一类。没有一个从名字看是建立接口所必需的 | 旧实现各方法传给内核的方法名字符串 |
| SIM 状态在哪个字段 | `IBISimAccessGetSimDataIndCb` 的标签 2，4 字节。标签 1 是实例号 | 处理函数 0x1000c18e0 按成员偏移读取 |
| SIM 状态各取值的名字 | 没读到。名字函数 `asString(IBISimAccessSimState)` 在一个没有取出的库里 | 导入表 |
| 数据呼叫的应答带什么 | 结果、原因、上下文号 `cid`、会话管理原因 | 0x100026fec 的日志 |
| 通路绑定之后 | 应答成功即开始配置 IP | 0x100035320 的日志“startIPConfig upon DataPathRsp” |

于是数据部分的顺序是：模式置为在线，等注册，发数据呼叫并从应答取 `cid`，收激活指示得到地址和 DNS，发通路绑定，应答成功后给 `pdp_ip0` 配地址和路由。激活指示与通路绑定谁先谁后是从日志措辞推的。

“`AppleIPAppender` 不需要任何调用”只是按名字判断，要在硬件上验证。

## 探针

| 模式 | 做什么 | 回答的问题 |
|---|---|---|
| `services` | 在 I/O 注册表里数七个内核服务的实例 | 用默认内核时 `AppleIPAppender` 是否注册；用蜂窝内核时两个基带驱动是否匹配上 |
| `radio` | 调用 macOS 自带的 `TelephonyRadiosGetProduct`、`TelephonyRadiosGetRadio`、`TelephonyRadiosGetRadioVendor` 和 `capabilities::radio::ice` | [第八轮](offline-08.md)留下的未知：macOS 用户态是否把设备认成 ICE19，预期基带类型为 8 |
| `load <目录>` | 对目录下每个 Mach-O 文件调用 `dlopen`，再查 16 个入口符号 | 搬来的库在这套 macOS 里能否加载，守护进程要调用的入口是否都在 |

`load` 会执行这些库的初始化函数，但不调用其中任何函数。它是唯一会映射非 macOS 自带代码的模式，上机前单独征求同意。库之间按 iPadOS 的安装路径互相引用，工具把目录树里放着库和框架的文件夹设进 `DYLD_LIBRARY_PATH` 和 `DYLD_FRAMEWORK_PATH` 后重新执行自己，所以可以直接指向 `source/scratch/o7/modem` 这样按安装路径排布的目录。

16 个入口对应[第七轮](offline-07.md)到[第十轮](offline-10.md)的各步：固件加载库三个，上电和复位线两个，ARI 服务端两个，ARI 客户端三个，五种请求的构造函数，PDP 辅助库一个。

## 复核

```bash
make -C source/shims ../out/shims/j418_modem_probe
source/out/shims/j418_modem_probe services
source/out/shims/j418_modem_probe radio
```

探针不在默认的 `all` 目标里，默认构建的产物不变。它按项目惯例编成 arm64e，在没有开启 arm64e 预览 ABI 的 Mac 上不能运行。开发机上另编了一份 arm64 试过：`services` 七项都是 0，`radio` 报产品 32770、基带类型 0；`load` 用一个假库和它依赖的一个假框架试过，按安装路径排布，加载和符号查找都按预期。

## 下一步

1. 设备：运行清点脚本，以及探针的 `services` 和 `radio`。
2. 设备，需单独同意：把 22 个库放到 iPad 上的一个临时目录，运行探针的 `load`。`source/scratch/o7/modem` 里现在是 21 个，要先补上 libARIServer。
3. 两项结果齐全后写守护进程：进程名 `basebandd`，声明 Mach 服务，启动 ARI 服务端。
