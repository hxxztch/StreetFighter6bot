# 街霸 6 机器人离线回归

在仓库根目录执行。使用独立的 Python 进程运行入口，避免直接加载本地配置。无需 QQ 或 Capcom 账号。

```powershell
python -m pip install -r requirements.txt
python -B -X utf8 tests/run.py
```

按用例编号或方法名片段选择一组测试，例如只检查授权与拒绝处理。

```powershell
python -B -X utf8 tests/run.py -k C407,C408,C409
```

入口清除本次进程中的机器人配置变量，禁用项目环境文件，使用临时数据库、模拟消息和合成玩家数据。测试进程会拒绝非回环的 Python 网络连接。用例失败或发现未处理的异步异常时返回非零退出码。请同时核对执行数量和跳过数量。

## 完整覆盖条件

- 当前共 419 项。建议使用 Windows x64、Python 3.8 或 3.12、支持中文的字体及本项目依赖。
- C393 至 C395、C413 使用 Node.js 执行实际的页面字段筛选逻辑。请让 node 在当前终端中可用。
- C401 至 C406、C418 使用 Windows、.NET Framework 4.8、Microsoft Edge WebView2 运行时及本地 SDK 程序集。先按项目根目录的 [安装说明](../README.md) 构建专用窗口。初次安装可能需要联网下载 SDK。测试使用临时编译副本和本机提供的合成页面。
- 平台组件缺失时部分测试可能跳过。离线通过不能确认实际账号授权、QQ 图片权限或真实玩家战绩。
