# 第十四轮 · 按上机结果修正搬运清单和守护进程

2026-12-30，基于 `9473a6b`。只读分析加工具修改。没有运行任何搬来的库，本轮没有接触 iPad。

**结论**　[首次上机](session-01-result.md)暴露的三个问题都有了离线答案。搬运清单加上 iPadOS 版的两个判断库后是 24 个，结构校验全部通过。NVM 的位置是根目录下的 `bbfs`，守护进程的参数含义不变，只是检查的路径要多一层。只有 `psi_ram2.bin` 不是问题，四个 PSI 文件都是有哪个加载哪个。剩下一个只能在设备上回答的问题：磁盘上的副本能不能盖过共享缓存里 macOS 自带的那两个库。

## 搬运清单：22 变 24

[清单工具](../../source/tools/j418_userland.py)原来的规则是 macOS 有的库就用 macOS 的。现在多了一张表 `REPLACED`，列出 macOS 虽然有、但必须用 iPadOS 版的库：

- `/usr/lib/libTelephonyUtilDynamic.dylib`
- `/usr/lib/libTelephonyCapabilities.dylib`

| 项目 | 之前 | 现在 |
|---|---|---|
| 要搬的库 | 22 | 24 |
| 仍由 macOS 提供的库 | 20 | 20 |
| 对照 macOS 导出表检查的符号 | 2,992 | 3,316 |
| 缺失的强符号、弱符号 | 0、0 | 0、0 |
| 提取副本的结构校验 | 22 过 | 24 过，0 败，绑定 4,248 项 |

两个新副本的 sha256 前缀：`libTelephonyUtilDynamic` 为 `803c5634e8e0b498`，`libTelephonyCapabilities` 为 `48528979fa50c625`。两个库都没有 Objective-C 类，与 macOS 自带的那份同时存在于一个进程时不会有类名冲突。

## 没有离线答案的问题

这两个库在 macOS 上位于共享缓存，安装名与搬来的副本相同。守护进程靠 `DYLD_LIBRARY_PATH` 让加载器先找副本所在的目录。加载器是否允许磁盘上的文件盖过缓存里的同名库，没有依据。

守护进程的 `check` 现在会打印基带类型是由哪个文件答出来的。副本生效时类型是 8，路径在 `--libs` 给的目录下；没生效时类型是 0，路径是 `/usr/lib/libTelephonyUtilDynamic.dylib`。

不生效时的备选做法：给两个副本换安装名，并改写其余 22 个库里对它们的引用，然后重新构建。提取出的副本所有绑定都是按名字在已加载的库里查找，所以还要保证副本先于 macOS 自带的那份加载。这条路没有试。

## NVM 的位置

读了 0x1001551a0 和 0x1000aae64：NVM 目录是根目录表里键 2 的那一项，也就是 `RemoteFSRoot`，后面接 `/bbfs/`。`static.nvm`、`dynamic.nvm`、`mrc.dat` 都在这个目录里。这与设备上看到的一致：基带数据卷在 iPadOS 下挂在 `RemoteFSRoot` 的缺省位置，文件在卷的 `bbfs` 目录里。

[第十二轮](offline-12.md)说对了一半：库里写死的完整路径 `/var/wireless/baseband_data/bbfs/` 确实属于另一个基带系列，但 ICE 自己也用 `bbfs` 这一层，只是从选项拼出来。

`calib.nvm`、`prov.nvm`、`bbpac.der` 不是磁盘上的文件。0x100086204 是一张对照表，把工厂数据的类别对到发给基带时用的名字：

| 工厂数据类别 | 名字 | 设备上有吗 |
|---|---|---|
| `bbcl` | `calib.nvm` | 有 |
| `bbpv` | `prov.nvm` | 有 |
| `bbpc` | `bbpac.der` | 没有 |
| `bbst` | `static.nvm` | 没有 |
| `bbdy` | `dynamic.nvm` | 没有 |

[第七轮](offline-07.md)把这三个名字列成了 NVM 目录下的文件，是错的。缺 `bbpc` 会不会让启动失败没有读。

## PSI 文件

读了 `BBUICE16UpdateSource` 的 0x1000a9ec8。`psi_ram.bin`、`psi_ram2.bin`、`restorepsi.bin`、`restorepsi2.bin` 四个名字依次处理，每个都是先问固件目录里有没有，没有就跳过，有才加载，加载失败才报错。所以设备上只有 `psi_ram2.bin` 是正常状态。之后按什么在两个 PSI 之间选没有读，按文件名推断是芯片版本。

## 守护进程的改动

[j418_basebandd.c](../../source/shims/j418_basebandd.c) 的 `check`：

- 固件目录：要求 `ebl.bin` 和 `bbticket.der`，两个 PSI 至少有一个。
- NVM：检查 `--nvm` 目录下的 `bbfs/static.nvm` 和 `bbfs/dynamic.nvm`。
- 基带类型：同时打印答出它的文件路径。

`run` 的逻辑没有变。

## 复核

| 检查 | 结果 |
|---|---|
| 清单工具的单元测试，新增一项 | 16 项通过 |
| 清单与结构校验，`j418_userland.py scratch/o2 --set modem --extracted scratch/o7/modem` | 见上表 |
| 守护进程本机编译，arm64 与 arm64e | 无警告 |
| 本机 `check`，用按设备布局摆的空文件 | 固件和 NVM 各项按预期报告；去掉 PSI 后多报一个问题 |
| 本机把 `--nvm` 指到 `/Volumes/Baseband Data` | 不带 `--real-nvm` 时多报一个问题 |

## 下一次上机要做的

都需要用户同意，因为会执行搬来的库的初始化函数：

1. 把 24 个库复制到数据卷上的临时目录，运行守护进程的 `check --libs`。看 21 个入口是否齐、基带类型是否为 8、由哪个文件答出。
2. 类型仍为 0 时，改走换安装名的备选做法，再试一次。

固件、票据、工厂数据、NVM 的副本怎么做，等第 1 步过了再定。那需要再次只读挂载两个卷并复制文件内容，是比清点更进一步的动作。
