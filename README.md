# AZEX

从碧蓝航线 CN 游戏资源服务器独立获取、解密和反编译 Lua，通过 GitHub Actions 自动提交到本仓库。提取器使用公开组件重建；构建过程和日常更新均不需要访问原作者的私有 AZEX 镜像。

当前部署仅运行 **CN**。不会调度其他区服。

## 运行与输出

在 [Actions → Extract and update CN Lua](https://github.com/lqaqlaaa/AZEX/actions/workflows/update.yml) 选择 **Run workflow**：

- `update`：读取最新 CN 清单，获取 `scripts32` 与全部 `sharecfgdata/*`，生成 Lua，完成无变化重跑验证后提交结果。
- `smoke`：抽取 40 份脚本和两个小配置资源用于诊断，输出只保存在 Actions artifact。

完整输出位于 `CN/`，其中 `CN/sharecfgdata/` 存放分段配置。`versions/CN.txt` 只在全部资源成功后更新；`.azex/CN.json` 保存内容哈希和处理状态。失败运行可能提交已通过验证的部分结果，其提交消息会标记 `partial`，该状态不代表整个版本提取成功。

Actions artifact 保留提取报告、两次运行的对比报告和有大小上限的失败复现样本。Actions 页面显示完整的解码、编译验证和提交结果。

## 校验与增量更新

下载文件须通过清单中的大小和 MD5 校验。AssetBundle 解密后由 UnityPy 提取二进制 TextAssets，再由固定版本的原生解码器还原为标准 LuaJIT 字节码，最后用 LJD 生成 Lua。

`sharecfgdata` 包含多段独立字节码，按原顺序逐段解码和反编译。生成的 Lua 仅做 LuaJIT 编译检查，不执行游戏脚本。反编译结果保留可阅读源码，格式不承诺与其他提取器逐字一致。

只有输入内容、工具指纹和已有输出哈希都一致才复用缓存。单个文件失败会保留上次有效输出；只有完整成功的资源才能移除其失效文件。每次完整更新会再运行一次提取器，要求复用全部输出且文件和状态无变化，再提交。

## 本地运行

在 Linux x86_64 安装 Python 3.11、`gcc-multilib`、`g++-multilib`、`make`、`patch` 和 `luajit`：

```sh
python -m pip install -r requirements.txt
python native/build_decoders.py --output-dir build/tools --build-dir build/native --cache-dir cache/sources
python native/verify_decoders.py --bin-dir build/tools
python -m unittest discover -s tests -v
python -m azex lua CN
python scripts/verify_replay.py CN
```

原生工具使用 32 位 FR1 字节码，Actions 会安装相应运行库。依赖和源码版本固定在 `requirements.txt` 与 `native/sources.lock.json` 中。

自动提交使用工作流的 `GITHUB_TOKEN` 和 `contents: write` 权限，无需长期保存个人访问令牌。组件来源和许可见 [THIRD_PARTY.md](THIRD_PARTY.md) 与 [native/THIRD_PARTY_NOTICES.md](native/THIRD_PARTY_NOTICES.md)。
