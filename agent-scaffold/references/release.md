# 发布归档检查

仅适用于根目录 `dist/`。用 Python 3.10+，在交付前或 CI 的发布步骤执行：

```sh
python -I <skill>/scripts/check_release.py . release.json
```

可信清单由工程维护，不从待验包反推版本或摘要。键为归档文件名，`version` 为应出现在文件名中的版本。示例：

```json
{
  "app-1.2.3.exe": {"version":"1.2.3", "source":"build/app.exe"},
  "kit-1.2.3.zip": {"version":"1.2.3", "members":["app-1.2.3.exe"]}
}
```

每项选择一种依据：独立构建文件 `source`（相对工程根）、独立记录的 `sha256`（小写）、`members`（精确匹配已校验的平铺文件，不允许嵌套包）或工程专用 `policy`。清单外的历史文件不参与。退出 0 输出摘要，非零停止交付。脚本只读，不复制、不签名、不安装钩子。

签名包必须用工程包装脚本调用 `check(root, plan, verify)`。回调 `verify(path, policy)` 用固定的可信工具校验签名、平台、实际版本和载荷来源，全部符合才返回 `True`。命令行遇到 `policy` 直接失败；普通文件名和摘要检查不能替代验签。只从可信路径加载检查器和回调。旧工程需在发布规则中登记工程命令，不用强制覆盖模板。
