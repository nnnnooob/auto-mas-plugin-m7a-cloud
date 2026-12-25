<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "zh_CN": "三月七（云游戏多账号）",
    "en": "March7th (Cloud Multi-Account)"
  },
  "description_i18n": {
    "zh_CN": "按账号独立保存三月七 config.yaml 与云游戏浏览器目录，配置/运行时自动覆盖并还原。",
    "en": "Per-account March7th config.yaml and isolated Cloud HSR browser profiles with automatic overlay and restore."
  },
  "tags_i18n": {
    "zh_CN": ["星铁", "三月七", "云游戏", "多账号"],
    "en": ["HSR", "March7th", "Cloud", "Multi-Account"]
  }
}
-->

# auto-mas-m7a-cloud-adapter

适用于 **AUTO-MAS `v5.10.0-beta.3+`** 的三月七小助手（March7thAssistant）云游戏多账号插件。

参考 MaaEnd 的配置接管思路：在每个账号运行或配置前，自动将**该账号专属的 `config.yaml` 与云游戏浏览器资料目录（`userdata/browser`）**切换进三月七目录，结束后自动还原三月七原有现场。

## 解决什么问题

- 官方 `m7a_adapter` 为纯直控模式，不覆写 `config.yaml`，也不隔离云游戏浏览器目录，导致三月七只能做本地客户端多账号、无法做**云·星穹铁道多账号**。
- 本插件为每个 AUTO-MAS 账号在 `data/m7a_cloud_profiles/<托管UID>/<账号UID>/` 下独立维护：
  - `config.yaml`（该账号独立的日常/差分/货币战争等玩法设置）
  - `browser/`（该账号独立的云·星穹铁道浏览器登录态，通过 Windows NTFS 目录联接零拷贝挂载，跨盘也可用、不需管理员权限）

## 安装方法（AUTO-MAS `v5.10.0-beta.3`）

### 方式一：本地源码目录加载（最简单，推荐）

1. 将整个 `auto-mas-plugin-m7a-cloud` 文件夹复制到 AUTO-MAS 安装目录的 `plugins` 下，重命名为 `m7a_cloud_adapter`：
   ```text
   C:\Program Files\AUTO-MAS\plugins\m7a_cloud_adapter\
   ├── pyproject.toml
   ├── README.md
   └── src\m7a_cloud_adapter\...
   ```
2. 重启 AUTO-MAS，进入 **「设置 → 插件中心」** 启用 **「三月七（云游戏多账号）」**。

### 方式二：安装 `.whl` 包

如果已构建 `dist/auto_mas_m7a_cloud_adapter-*.whl`，可在 AUTO-MAS 虚拟环境中用 `uv pip install` 安装后重启启用。

## 使用步骤

1. 新建托管，类型选 **「三月七（云游戏多账号）」**（`M7ACloud`），填写三月七安装目录（含 `m7a.exe` 与 `March7th Launcher.exe`）。
2. 为每个星铁账号新建一条账号记录（如「大号」「小号1」「小号2」）。
3. 依次进入每个账号页，点击 **「配置该账号（打开三月七）」**：
   - 插件会自动暂存三月七原配置，切入该账号的 `config.yaml`（自动开启 `cloud_game_enable: true` 与 `browser_persistent_enable: true`）并挂载该账号专属 `browser/` 目录；
   - 在弹出的三月七界面里改好该号的玩法配置，并启动一次云游戏扫码登录该账号；
   - 关闭三月七界面后，插件自动把修改后的 `config.yaml` 保存回该账号目录，并还原三月七原现场。
4. 把托管加入调度队列，定时运行即可自动按账号依次切换配置与云游戏登录态。
