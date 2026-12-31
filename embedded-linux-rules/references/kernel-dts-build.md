# 内核、驱动、DTS 与 SDK/Rootfs 构建细则

## 一、内核驱动与解绑生命周期

1. **禁止 `devm_kzalloc` + `misc_register` 无保护暴露**：设备驱动 `remove`/unbind 后 `devm_*` 托管内存即被释放，而 `misc_deregister()` 本身**不保证**等待全部已打开的 FD 关闭；若用户态仍持 FD 调用 `ioctl`/`read`/`write`，将直接触发 Use-After-Free。驱动必须自行维护活动引用计数（`kref`）、解绑状态与最终 `release` 释放的对象生命周期闭环。
2. **原子与中断上下文**：硬中断、软中断与持 `spinlock` 期间严禁调用可能睡眠的函数（`msleep`、`mutex_lock`、`kmalloc(GFP_KERNEL)`、`copy_from/to_user`）。
3. **硬件描述符优先**：新驱动统一经由 DTS + `devm_gpiod_get*` / `devm_clk_get` / `devm_ioremap_resource` 获取资源，不硬编码 GPIO 全局编号或寄存器物理地址。

## 二、DTS 预处理展开核查要点

不得仅凭单文件 `.dts` 文本静态下结论，必须以 `cpp` + `dtc` 展开后的最终生效设备树（或反编译 DTB）为验收对象：

- **pinmux 冲突**：核对所有 `status = "okay"` 节点的 `pinctrl-*` 引脚复用零冲突，且已从 `.dtsi` 继承的属性（如 `pinctrl-names = "default"`）不作误报。
- **调试控制台隔离**：确认 `chosen/stdout-path` 与 FIQ/串口控制台对应的 UART 未被 udev 规则或业务配置绑定为编码器/422/手轮通道。
- **实时与外设契约**：对契约明确要求禁 DMA 的高实时串口确认已 `/delete-property/ dmas;` 与 `dma-names;`；对低延迟 SPI 控制器核查 runtime PM autosuspend 是否需要 `power/control=on`；核对目标板 `bootargs`（如 `isolcpus`、`rcu_nocbs`、`irqaffinity`、`spidev.bufsiz`）。
- **冻结门禁**：开发阶段 DTS 允许存在明确标注的 `TODO` 占位，但正式板发布门禁必须实现阻断型 `TODO` 零残留。

## 三、SDK / Rootfs 挂载安全与多板一致性

1. **防误删宿主机挂载点**：
   - 任何涉及 `chroot` / `debootstrap` / `rm -rf <rootfs_dir>` 的脚本，执行删除前必须解析 `/proc/self/mountinfo` 断言目标目录前缀下零活动挂载（`assert_no_active_mounts_under`），并用目录级 `flock` 防止并发构建踩踏。
   - 禁止在 `umount -lf`（lazy unmount）后继续执行 `rm -rf`：lazy 卸载仅解除命名空间路径可见性，未保证挂载点真正脱离。
2. **多板防混包**：
   - 不同板型/profile（如开发板桌面镜像 vs 工业量产最小镜像）必须使用带板型标识的独立归档名，或在打包前强制比对 rootfs 内 `/etc/board-profile` 与当前 SDK `defconfig`/`RK_KERNEL_DTS_NAME` 一致。
   - 镜像生成必须写同目录临时文件 → 校验完整性 → 原子 `mv -fT` 替换，避免中途失败丢失上一可用镜像。
3. **交叉构建与部署**：
   - 关键硬件依赖（如 `libgpiod >= 2.0`）在正式硬件交叉构建中默认 `REQUIRED`，禁止 `pkg-config` 失效时静默降级为无硬件模拟二进制。
   - 消除依赖脆弱相对目录层级（如 `prefix=/../../thirdparty`）的 `.pc` 覆写，改由构建脚本生成确定路径或 CMake `find_package`。
   - 生产与测试部署脚本严禁直接 `scp` 覆写运行中的可执行文件（`ETXTBSY` / 半写混版），必须停服务或上传临时文件 → SHA-256 校验 → `fsync` → 原子 `mv` → 重启验收。
