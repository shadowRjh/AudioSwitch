# 发布到 GitHub · 操作手册

> 这台开发机上**没有安装 Git**，所以本手册里所有 `git` 命令都需要在另一台
> 装有 [Git for Windows](https://git-scm.com/download/win) 的机器上执行；
> 如果就在同一台机器上操作，请先安装 Git for Windows 并重新打开终端，
> 用 `git --version` 确认可用。
>
> 把整个项目目录（含 `audio_switch/`、`tests/`、`docs/`、`assets/`、`.github/`）
> 原样拷贝到那台机器，在项目根目录执行下面的命令即可。全程约 5 分钟。

---

## 0. 上传前检查清单

逐项打勾，全部通过再 `git add`：

- [ ] `docs/images/main.png`（主界面）与 `docs/images/settings.png`（设置窗口）已生成，
      否则 README 头部的截图会是坏图。
- [ ] 版本号一致：`audio_switch/__init__.py` 里是 `__version__ = "1.1.0"`，
      `CHANGELOG.md` 第一个版本号也是 `1.1.0`。
- [ ] 无头冒烟测试通过（不需要声卡/桌面）：

      python tests\test_smoke_headless.py

      看到 `全部检查通过`、退出码 0 即可。
- [ ] 没有个人绝对路径。搜索一遍源码与文档：

      Select-String -Path (Get-ChildItem -Recurse -File -Include *.md,*.py,*.pyw,*.ps1,*.yml,*.txt) `
        -Pattern 'E:\\deepseek|C:\\Users\\[^\\]+' | Select-Object Path,LineNumber,Line

      应当只剩 `docs/PUBLISH.md` 这类示例/说明文字；出现在 README、源码、测试里的
      真实路径必须改成相对路径或占位符。
- [ ] 没有把本机测试产物带进仓库（`.gitignore` 已覆盖，提交前再用 `git status --short` 确认）：
      `tests/_appdata/`、`tests/*_preview*.png`、`tests/app_from_shortcut.png`、
      `tests/app_preview*.png`、`__pycache__/`、`*.log`。
- [ ] 仓库里没有 `%APPDATA%\AudioSwitch\` 下的配置/日志（它们本来就在用户目录，不会进仓库）。
- [ ] 仓库里没有任何令牌、密码、私钥（GitHub PAT、邮箱密码等）。
- [ ] `README.md` / `README.en.md` / `LICENSE` / `CHANGELOG.md` / `.github/workflows/ci.yml`
      都在，且 `.github/ISSUE_TEMPLATE/` 下两个表单文件名正确。

---

## 1. 配置 Git 身份（只需一次）

```powershell
git config --global user.name  "你的名字"
git config --global user.email "你的邮箱@example.com"
git config --global init.defaultBranch main
# 仓库用 .gitattributes 统一换行，关闭 Git 的自动 CRLF 转换避免相互打架
git config --global core.autocrlf false
```

确认：

```powershell
git config --global --list
```

---

## 2. 在本地仓库初始化并提交

```powershell
cd E:\path\to\AudioSwitch        # 换成你解压/拷贝后的项目根目录
git init -b main                 # 旧版 Git 不支持 -b：先 git init，再 git branch -M main
git add .
git status --short               # 逐行检查：不该出现的文件（日志、截图、__pycache__）现在删掉
git commit -m "AudioSwitch 1.1.0: tray, autostart, hotkey settings, volume control"
```

如果 `git status --short` 里出现了本机产物（例如 `tests/gui_preview.png`），
说明 `.gitignore` 被改坏了，先把它加回去再提交，或执行：

```powershell
git rm --cached -r --ignore-unmatch tests/_appdata __pycache__
git add .
```

---

## 3. 在 GitHub 上创建空仓库

1. 打开 <https://github.com/new>。
2. **Repository name** 填 `AudioSwitch`（大小写随意，建议与程序名一致）。
3. **Description** 可填：
   `Windows tray utility to switch default audio devices with global hotkeys.`
4. 选择 **Public**（要公开分享）。
5. **不要**勾选 *Add a README file*、*Add .gitignore*、*Choose a license* ——
   本地已经全部准备好，勾了反而要先合并冲突。
6. 点 **Create repository**。

---

## 4. 关联远端并推送

复制 GitHub 页面上给出的仓库地址，然后：

```powershell
git remote add origin https://github.com/<你的用户名>/AudioSwitch.git
git remote -v
git push -u origin main
```

- 走 HTTPS 时，密码处填 **Personal Access Token**（不是账户密码）；
  推荐装好 Git Credential Manager，首次推送会弹浏览器登录，之后自动记住。
- 想用 SSH：

      git remote set-url origin git@github.com:<你的用户名>/AudioSwitch.git
      ssh -T git@github.com
      git push -u origin main

推送成功后刷新仓库页面，README、徽章、两张截图应正常显示。

---

## 5. 打版本标签（v1.1.0）

```powershell
git tag -a v1.1.0 -m "AudioSwitch 1.1.0"
git push origin v1.1.0
# 以后有多个 tag 想一次推完：git push --tags
```

再在 GitHub 上发布 Release（可选但推荐）：

1. 仓库页右侧 **Releases** → **Draft a new release**。
2. **Choose a tag** 选 `v1.1.0`。
3. 标题填 `AudioSwitch 1.1.0`。
4. 把 `CHANGELOG.md` 里 `[1.1.0]` 段落复制到描述里。
5. 点 **Publish release**。

---

## 6. 推送后验证

- [ ] 仓库首页的 README 正常渲染，中文/English 切换链接互通。
- [ ] `docs/images/main.png`、`docs/images/settings.png` 能点开。
- [ ] 右上角 **Actions** 里 `CI` 工作流在 `windows-latest` 上跑绿
      （首次可能要等 1–2 分钟装依赖）。CI 只验证无头部分：
      全仓库字节编译 + `tests/test_smoke_headless.py`。
- [ ] **Insights → Contributors** 显示提交；**Tags** 里有 `v1.1.0`。
- [ ] 在手机/未登录浏览器打开一次，确认没有私有依赖、没有绝对路径。

---

## 7. 之后的日常更新

```powershell
git pull --rebase origin main        # 先同步远端
# ……改代码/文档，更新 CHANGELOG 与 audio_switch/__init__.py 的版本号……
python tests\test_smoke_headless.py
git add -A
git commit -m "描述这次改动"
git push origin main
```

发新版本时，重复第 5 步（tag 换成 `v1.1.1`、`v1.2.0` 等），
并把版本号、README 里的版本说明与 CHANGELOG 一起改掉。

---

## 8. 常见问题

**推送报 403 / Authentication failed**
：HTTPS 密码处要用 Personal Access Token（classic 勾 `repo` 权限，或 fine-grained 勾
当前仓库的 Contents 读写），不能用 GitHub 账户密码。

**远端已经有 README，推送被拒绝**
：创建仓库时不要初始化任何文件。若已经初始化了：

```powershell
git pull --rebase origin main
git push -u origin main
```

**`git add .` 之后发现混进了预览截图/日志**
：检查 `.gitignore` 是否被改过；已误提交的用
`git rm --cached <文件>` 移除后再提交（工作区文件保留）。

**截图在 GitHub 上不显示**
：README 里引用的是相对路径 `docs/images/main.png`，必须把两个 PNG 一起提交，
文件名区分大小写。

**CI 红了**
：点进失败的 step 看日志。无头冒烟测试不依赖声卡与桌面，本地
`python tests\test_smoke_headless.py` 能复现同样的检查；CI 另外还会对
全仓库 `.py` / `.pyw` 做 `py_compile`，本地有语法错的模块会先在这一步暴露。
