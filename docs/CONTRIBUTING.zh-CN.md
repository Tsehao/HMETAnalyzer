[English](CONTRIBUTING.md) · **简体中文**

# 参与贡献

HMET Analyzer（`v0.1.7-beta`）是一套面向科研用途的独立维护工具。欢迎提交缺陷报告、新增眼动仪数据格式说明以及改进建议。

## 提交问题报告

请前往 [Issues](https://github.com/Tsehao/HMETAnalyzer/issues/new/choose) 选择对应模板提交反馈。尽量写明软件版本号、Windows 与显卡配置、触发步骤以及实际表现。如果可以提供日志，会更容易定位问题，日志路径说明见 [docs/architecture/LOGGING.md](architecture/LOGGING.md)。

**请勿上传包含人脸、人物、车牌号或隐私 GPS 轨迹的原始录像文件。** 简要文字描述或裁剪后的截图即可满足排查需求。

## 申请适配其他眼动仪

欢迎发起“新增眼动仪支持” Issue。软件内部使用的统一数据格式见 [docs/DATA_FORMAT.zh-CN.md](DATA_FORMAT.zh-CN.md)；提交需求时请附上设备导出清单（文件名、表头列名与一小段脱敏示例）。

## 提交 Pull Request

除了小型缺陷修复之外的改动，建议先开 Issue 对齐设计方案。提交 PR 时请说明改动范围及本地验证方式（例如通过 `software\scripts\dev_env.bat pytest` 或 `software\scripts\dev_env.bat app --check`）。

向本仓库提交代码即代表你同意你的贡献按本项目的 [PolyForm Noncommercial 1.0.0](../LICENSE) 协议对外分发。

## 第三方代码与权重规定

禁止把第三方源码树或模型权重直接提交到 git 仓库。新增依赖应在 `software/scripts/fetch_third_party.py` 或 `MODEL_ASSETS_MANIFEST.json` 清单中登记来源与校验信息，并在 [THIRD_PARTY_NOTICES.zh-CN.md](THIRD_PARTY_NOTICES.zh-CN.md) 中补充许可说明。
