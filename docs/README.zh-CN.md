<p align="center">
  <img src="../resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="../README.md">English</a> · <a href="../README.ru.md">Русский</a> · <b>简体中文</b> · <a href="README.es.md">Español</a> · <a href="README.pt-BR.md">Português</a> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **重要**：DiskManager 用于监测磁盘健康状况。使用任何恢复功能之前，请务必先备份数据。参见[风险警告](RISK_WARNINGS.md)（英文）。

一款 Linux 桌面程序：监视磁盘的健康状况，在数据丢失之前提醒您。它常驻系统托盘，借助久经考验的工具读取 SMART，并用通俗的语言解释结果：发生了什么，哪些操作可以放心点击，哪些不可以。

![概览](screenshots/zh_CN/summary.png)

## 功能

- **托盘监测**：一个图标汇总所有磁盘的状态，每个磁盘都有自己的菜单
- **完整检查**：一个按钮完成所有步骤，给出易懂的结论和详细报告
- **诊断**：SMART 自检、错误日志、数据线和接口检查、SSD 磨损、温度
- **表面检查**：显示读取缓慢和无法读取区域的地图；下一份报告会指出变化
- **维护**：TRIM、文件系统检查、刷新慢块、出售前擦除磁盘
- **数据恢复**：通过 ddrescue 和 OpenSuperClone 逐步复制故障磁盘，识别假冒闪存盘（F3）
- **速度测试**：基于 fio 的测试，以及覆盖整个磁盘的快速读取速度图
- **邮件提醒**：磁盘开始出现故障时发送邮件（程序运行期间）
- **AI 访问（MCP）**：仅在您批准后、在限定时间内有效。AI 永远不能格式化、擦除或克隆磁盘。参见 [SECURITY.md](../SECURITY.md)（英文）
- **15 种语言**：界面和内置帮助都已翻译

| 诊断 | 维护 | 数据恢复 |
|---|---|---|
| ![诊断](screenshots/zh_CN/diagnostics.png) | ![维护](screenshots/zh_CN/maintenance.png) | ![数据恢复](screenshots/zh_CN/recovery.png) |
| **检查历史** | **速度测试** | **设置** |
| ![检查历史](screenshots/zh_CN/history.png) | ![速度测试](screenshots/zh_CN/speedtest.png) | ![设置](screenshots/zh_CN/settings.png) |

## 安装

需要 Debian 12、Ubuntu 24.04 或更新版本（或基于它们的发行版）。

1. 从[最新版本](https://github.com/solvikit/diskmanager/releases/latest)下载 `diskmanager_<version>_all.deb`。
2. 双击该文件，软件包管理器会开始安装。
3. 确认安装。程序会出现在菜单中，并随系统启动。

或者在下载文件夹中打开终端：

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # 可选：需要同一版本的 .sha256 文件
sudo apt install ./diskmanager_*_all.deb
```

更新时用同样的方式直接覆盖安装即可。卸载：`sudo apt remove diskmanager`。

**其他发行版**：在 Arch、Fedora 或 NixOS 上请从源代码运行（见下文）。欢迎贡献 `PKGBUILD` 或 `.spec`。

## 从源代码运行

请先安装[系统依赖](../CONTRIBUTING.md#running-from-source)（英文说明）。CI 使用 Ubuntu 24.04 和 Python 3.12；需要 Python 3.11 或更新版本。

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv && venv/bin/pip install -r requirements.txt   # 只需一次
venv/bin/python3 main.py
```

从源代码运行时，还需安装一次读取 SMART 所需的辅助程序：`scripts/setup_pkexec_helper_policy.sh`。`.deb` 软件包会自动安装它。

## 安全

- **不要以 root 身份运行程序**。需要管理员权限时，程序会自行请求密码。
- **先备份**，再进行任何恢复操作。
- **自动模式只读取数据**，不会向磁盘写入任何内容。
- **危险操作需要多次确认**。

## 帮助与反馈

- [使用指南](../resources/help/zh_CN.md)（中文）
- 发现错误或有建议？[提交 issue](https://github.com/solvikit/diskmanager/issues/new/choose)，请使用英语或俄语。
- 发现安全漏洞？[私下报告](https://github.com/solvikit/diskmanager/security/advisories/new)。
- 更多文档、所用工具及其作者：[英文 README](../README.md)。
- 翻译有误？欢迎[帮助改进](../CONTRIBUTING.md)。

## 许可证

DiskManager 是自由软件，采用 **GPL-3.0-only** 许可证，**不提供任何担保**。全文见 [LICENSE](../LICENSE)。
