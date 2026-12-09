# GTA VI 存档转换：Xbox 云存档 ⇄ PC 移植版（larp / VIctory）

把《Grand Theft Auto VI》的 Xbox 云存档（Save Garage 下载的那份）转换成 PC 兼容层
（larp、VIctory 及其分支）能直接读取的存档目录；反过来也能把 PC 上的进度取出来，
按 Xbox 的 blob 结构交回主机端。

纯 Python 标准库，无第三方依赖；不读取、不修改任何游戏资源文件，只处理存档 blob。

> 非官方工具，与 Rockstar Games、Microsoft、Save Garage、larp / VIctory 的作者均无关联。
> 只应用于你自己账号下、你自己拥有的游戏存档。

## 原理

两种格式装的是同一批 blob，区别只在"装法"：

| Save Garage（云存档） | larp / VIctory（PC） |
|---|---|
| `editable/<容器>/0000-Save Game Data` | `<saves>/<provider>/<scid>/<Name>~<hash>/v<N>/0` |
| `editable/<容器>/0001-Save Game Header` | `<saves>/<provider>/<scid>/<Name>~<hash>/v<N>/1` |
| `container-index.json` 里的显示名 | `<...>/v<N>/manifest` |

- `<Name>`：容器名，大小写敏感（`Player`、`SARC0000`…）。
- `<hash>`：容器名 UTF-8 字节的 **64 位 FNV-1a**，16 位小写十六进制。
- `v<N>`：提交版本号。运行时打开容器时取 **"0 号 blob 以 `ASAV` 开头、N 最大"** 的版本，
  写入时先落 `v<N>.new` 再一次 rename 提交，并在下次打开时清掉旧版本。
  因此导入的版本号必须大于目标里已有的最大值，否则旧档会压住新档。
- `manifest`：4 个「u32 小端长度 + UTF-8 字符串」——容器名、显示名、
  `Save Game Data`、`Save Game Header`（即 blob 0 / blob 1 的名字）。

转换只做重新装盘：`0`、`1` 两个 blob 逐字节复制，ASAV 头里的时间戳、ID、校验字段
都保持主机原样。完整字节布局见 [docs/FORMAT.md](docs/FORMAT.md)。

## 安装

不需要安装，克隆后直接用（Python 3.9+）：

```bash
git clone https://github.com/xiaoye1001/gta6-xbox-save-to-larp.git
cd gta6-xbox-save-to-larp
python xbox2larp.py --help
```

## 用法

### 1. 看一眼云存档里有什么

```bash
python xbox2larp.py info "<Save Garage 下载目录>"
```

输出容器列表、每个存档槽的标题与时间，以及它们将对应的目标目录名。

### 2. 转换

```bash
python xbox2larp.py convert "<Save Garage 下载目录>" --out staging
```

* 默认从下载里的 `workspace.json` 读取 title id 与 SCID，输出
  `staging/<TITLEID>/saves/0009000000000001/<SCID>/<容器>~<hash>/v1/{0,1,manifest}`。
* `--version-from "<目标 SCID 目录>"`：接着已有存档的计数往下排版本号
  （想让导入存档立刻生效时用这个）。
* `--exclude SettingsProfileSettings`：不导设置容器，只导进度。
* `--dry-run`：只打印计划。

### 3. 校验（强烈建议）

```bash
python xbox2larp.py verify staging --src "<Save Garage 下载目录>"
```

逐容器检查：目录名 hash、manifest 结构、blob 形状，以及 `0`/`1` 是否与源文件逐字节一致。

### 4. 安装到 PC 存档目录

先看计划（默认 dry-run）：

```bash
python xbox2larp.py install staging \
  --data-root "D:/GTA6/LauncherVI" \
  --title-id 7952987A \
  --scid 00000000-0000-0000-0000-00007952987a
```

确认无误后加 `--apply`：脚本会先把现有每个容器目录整份复制到
`<data-root>/<TITLEID>/save-backups/xbox-import-<时间戳>/`，
再写入新的 `v<N>`（自动取"现有最大值 + 1"），写完逐个 SHA-256 复核。

`--data-root` 就是兼容层的数据根目录（larp 的 `LARP_DATA_DIR`，常见为
`%LOCALAPPDATA%\larp`；VIctory 一般是 `%LOCALAPPDATA%\victory`）。

## 反向：PC 进度 → 主机

PC 上继续玩之后，如果想传回 Xbox：

1. 取目标容器里 N 最大的 `v<N>`；
2. 把 `0`、`1` 两个 blob 分别命名为 `Save Game Data`、`Save Game Header`
   （Save Garage 的 blob 命名即 `0000-Save Game Data` / `0001-Save Game Header`）；
3. 主机侧不需要 FNV 目录和 manifest。

## 常见问题

**导入后游戏还是读旧进度？**
导入版本的 `v<N>` 没有超过目标目录里的最大值。用 `--version-from` 重新生成，
或让 `install` 自动加一。

**能不能不覆盖现有进度、两条都留着？**
可以先整份备份 `<SCID>` 目录，切换时互相盖回；兼容层的启动器通常也有存档槽/备份功能。

**存档里没有 `SARC0003` 之类的容器？**
容器是游戏按需创建的，缺哪个不影响；导入时会自动补上。

**标题显示成乱码？**
Windows 老式控制台（cmd/conhost）不是 UTF-8。用 Windows Terminal，
或先 `chcp 65001`。

## 测试

```bash
python xbox2larp.py selftest      # FNV-1a 已知向量 + manifest 往返
python -m unittest discover -s tests
```

`tests/` 里用合成的 ASAV 数据跑完整的 convert → verify → 版本递增流程，
不需要任何游戏文件。

## 许可

MIT，见 [LICENSE](LICENSE)。

## 参考

- [Leonida Launcher 文档：存档目录与 `v<N>` 提交语义](https://raw.githubusercontent.com/ProjectLeonida/mandy/master/docs/launcher.md)
- [Save Garage + CNF Larp 的 Xbox→PC 存档转移案例](https://m.18183.com/news/yxxw/202612/9235927.html)
