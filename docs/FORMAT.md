# 存档容器字节布局

本文记录转换器实际依赖的字段。所有整数均为小端；字符串为 UTF-16LE 或带长度前缀的 UTF-8，
按字段说明。

## 1. Save Garage 下载目录

```
<下载>/
├── editable/
│   ├── 0000-Player/
│   │   ├── 0000-Save Game Data      # 容器第 0 个 blob（ASAV 载荷）
│   │   └── 0001-Save Game Header    # 容器第 1 个 blob（固定 296 字节）
│   └── 0001-SARC0000/ …
├── container-index.json             # 容器名、显示名、etag、时间、大小
└── workspace.json                   # target.title_id（十进制）、target.scid 等
```

目录名前缀是序号，与主机返回的顺序一致；容器名取第一个 `-` 之后的部分。

`container-index.json` 里每个 blob 的 `fileName` 形如 `Player,savedgame`，
`displayName` 就是容器的显示名。

## 2. Save Game Data（blob 0，ASAV）

偏移为 0 起。载入时只需要校验：magic、版本、时间戳、内嵌标题。

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | char[4] | `ASAV` |
| 0x04 | u32 | 格式版本，当前为 2 |
| 0x08 | u32 | 变体字段 A |
| 0x0C | u32 | 变体字段 B |
| 0x10 | u32 | 变体字段 C |
| 0x14 | u32 | 头部大小，368 |
| 0x18 | u32 | 变体字段 D |
| 0x1C | u32 | 变体字段 E |
| 0x20 | u32 | 时间戳（Unix 秒，UTC） |
| 0x24 | u32 | 0 |
| 0x28 | UTF-16LE | 存档标题，NUL 结尾 |

本作存在两种变体，用 `0x08 / 0x0C` 区分：

| 容器 | 0x08 | 0x0C | 0x10 | 0x18 | 0x1C |
|---|---|---|---|---|---|
| `Player`、`SettingsProfileSettings` | 3 或 2 | 1 | 0 | 0 | 载荷总长 |
| `SARC*`（分槽存档） | 1 | 3 | 384 | 载荷总长 − (35…47) | 与块表相关 |

两种变体的 0x08/0x0C 恰好互换，0x18/0x1C 的含义不同，转换器不解释这些字段，
只把整个 blob 原样复制——任何"重建头部"的做法都可能破坏主机侧的校验。

## 3. Save Game Header（blob 1，固定 296 字节）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | u32 | 头部版本，6 |
| 0x04 | u32 | 载荷字节数（= blob 0 长度） |
| 0x08 | u64 | 内容 ID / 哈希（主机侧生成，原样保留） |
| 0x10 | u32 | 时间戳，与 blob 0 的 0x20 相同 |
| 0x14 | 12 × u8 | 0 |
| 0x20 | u32 | 载荷字节数（部分变体在此处另有一个字段） |
| 0x24 | UTF-16LE | 名称/标题，NUL 结尾，其余补 0 |

`Player` 的 0x20 也是载荷长度；`SARC*` 的 0x20 是另一个值（块大小相关的量），
所以转换器只用 0x04 做长度校验。

## 4. manifest（每个版本目录一个）

4 个连续记录，每条为 `u32 长度 + 该长度的 UTF-8 字节`：

```
[u32][容器名] [u32][显示名] [u32]"Save Game Data" [u32]"Save Game Header"
```

例如 `Player` 为 4+6 + 4+6 + 4+14 + 4+16 = 58 字节；
`SettingsProfileSettings` 为 92 字节。没有尾部填充，也没有额外计数。

## 5. PC 存档目录

```
<data-root>/
└── <TITLEID 8 位十六进制>/
    ├── settings.ini                 # 兼容层自己的设置
    └── saves/
        └── 0009000000000001/        # 存档 provider
            └── <SCID>/              # 00000000-0000-0000-0000-00007952987a
                ├── Player~333dc56ddffd8ea0/
                │   └── v24/{0,1,manifest}
                └── SARC0000~f3a9b4e1a0576c96/
                    └── v3/{0,1,manifest}
```

- `<TITLEID>` 来自 `workspace.json` 的 `target.title_id`（十进制转 8 位十六进制）。
- `<SCID>` 即 `target.scid`。
- `provider` 目录名是常量 `0009000000000001`。
- 容器目录名 = `<容器名>~<FNV-1a 64(容器名) 的 16 位小写十六进制>`。

### 版本选择与提交

- 运行时：枚举 `v<N>`，取 `0` 以 `ASAV` 开头且 manifest 存在的最大 N。
- 写入时：先写 `v<N>.new`，一次 rename 变成 `v<N>` 完成提交；
  下次打开该容器时清掉更旧的版本。
- 因此导入的 N 必须大于目标里已有的最大 N，否则会被旧档压住。

### 观测到的版本号

同一账号下各容器的计数器互相独立（例如 `Player` v24、`SARC0015` v99、
`SARC0000` v3），这也说明 N 是"该容器第几次提交"，而不是全局序号。
