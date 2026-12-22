# CampusNetKit · 持续网络加速

## 普通用户双击运行

Windows 10/11 x64。EXE 自带运行环境，零第三方运行依赖，无需安装 Python、额外驱动或服务。只在手动启动后运行，不设置开机自启、计划任务或启动项。网络设置可持续生效，删除程序前请先按下文恢复。

以下描述对应本仓库源码。已发布的旧版 EXE 可能没有全部功能。

1. 在 [最新发布页](https://github.com/zhouwenp925/CampusNetKit/releases/latest) 的 **Assets** 中下载 [CampusNetKit.exe](https://github.com/zhouwenp925/CampusNetKit/releases/latest/download/CampusNetKit.exe)，放进自己有写入权限的文件夹。使用 Windows 10/11 x64 及系统自带的 Windows PowerShell 即可。
2. 连上 Wi-Fi、热点或网线，双击 **`CampusNetKit.exe`**。主窗口顶部显示版本号。想升级时点 **「检查更新」**，看完版本和更新说明再决定。启动时不会自动检查或安装更新。
3. 点 **「开启持续加速」**。等待网关与外网各 20 包基准、策略检查和各 20 包复测。看到绿色运行徽章就可以最小化。默认约每 12 秒测一次，无需反复点击。登录提醒出现时，点「立即打开登录页」，核对地址并在浏览器登录，软件会自动续测。
4. **普通权限**可持续监测、刷新 DNS 缓存、保护本机代理和提醒掉线。要允许自动写入 DNS 和网卡设置，点一次 **「提权自动修复」**，以同一账户确认 Windows 授权。窗口会重新打开，建立新的测速会话并保留原恢复记录。后续采样不会弹出授权框。网卡调整可能短暂断网，建议在本机操作。
5. 要结束时点 **「停止并恢复默认」**。等待探针结束和恢复完成。直接关闭主窗口也会尝试停止和恢复。若旧记录需要管理员权限且本次权限不足，可重新打开，点「一键恢复默认」。仅关闭窗口不会关闭另行启动的独立守护。

**Meta 或 VPN 接管默认路由时**，持续模式保留虚拟接口的驱动和 DNS，仍能查看实际走这条路径的测量结果。看不到物理 Wi-Fi 信号属于正常情况。无需关闭 Meta。

## 怎么更新和保留原设置

从 v1.0.1 开始，检查更新会优先读取 GitHub 最新正式版的 [update.json](https://github.com/zhouwenp925/CampusNetKit/releases/latest/download/update.json)。窗口显示「发布清单」时，无需使用 GitHub REST API 的匿名请求配额。清单缺失或读取失败时才尝试 API。若仍使用 v1.0.0 且遇到限流，请待配额恢复后重试，或下载最新 EXE 手动替换。

点「检查更新」→「立即下载并更新」→ 核对仓库名并确认。下载过程中可以取消。程序会尝试可用的系统代理与直连，按需断点重试。仅当同一发行版的 `SHA256SUMS.txt` 中有唯一同名记录且 SHA-256 相符时才继续。校验用于发现文件损坏，仍需确认信任发布者。

- 替换前会停止当前窗口的持续采样，保留已应用的网络设置和恢复记录。启动新版后可点「一键恢复默认」或重新开启持续模式。独立守护请先单独停止。
- 程序旁的 `data` 保存日志、快照、配置和恢复基线。移动程序时请一起移动这个目录。要从源码版切换到 EXE，可将 EXE 放在原项目根目录，先退出原来的实例。两个不同目录各用自己的数据。
- 下载失败可点「重试」或「打开 GitHub 发布页」，手动下载 EXE 和清单，用 `Get-FileHash .\CampusNetKit.exe -Algorithm SHA256` 核对。退出旧程序后只换 EXE，保留 `data`。替换失败请看 `data/updates/update_error.txt`，如果程序文件缺失且旁边有 `.old`，请在关闭相关进程后将其改回原名。
- 「尚未配置 GitHub 仓库地址」表示本地构建还没有发布来源。可在 EXE 旁新建 `data/update_config.json`，内容为 `{"github_repo":"你的用户名/CampusNetKit"}`。请换成实际公开仓库。环境变量 `CAMPUSNETKIT_GITHUB_REPO` 优先于配置文件，配置文件优先于内置地址。没有配置时不发送检查请求。

## 怎么看加速有没有用

- **顶部**显示当前网络、连接状态和链路速率。↑ / ↓ 是网卡两次读数之间的平均上传和下载速度，单位 KiB/s。链路速率不等于互联网带宽。信号越接近 0 dBm 通常越强。
- **三列对比**显示开启前、当前和持续均值，百分比为延迟相对基准的变化，绿色下降、红色上升。图下还显示刚开启和近 5 分钟的均值。每轮默认发网关和外网各 3 包，查询一次当前 DNS，再检查连通性。单轮波动较大时点「立即复测 20 包」，原基准不变。
- **趋势图**滚动显示最近 50 轮。灰虚线是基准，蓝线是实测延迟，绿标是自动适配或保护，红点是丢包或断网。缺少有效响应时曲线断开，数字显示「—」。网络切换或唤醒后重新测量，均值与波形从新基准开始，历史详情保留各段记录。
- **结论**综合延迟、丢包、网关和本机流量。网关正常而外网波动时可能是出口拥堵，本机流量突增时可暂停同步或下载后再测。未改参数时的差异只能说明自然波动。短样本或单个目标受限时，不能据此判断整条线路。
- 两个开关在启动持续模式前选择。常用校内域名可取消「自动优选 DNS」。取消「掉线与代理保护」会停止本窗口的登录提醒与坏代理保护。

## 在软件内直接看日志

| 想看什么 | 在哪里看 |
| --- | --- |
| 刚才做了什么 | 主窗口点「展开实时日志」，再次点击收起 |
| 只看异常或自动修复 | 「日志与历史对比」→「实时在线预览」。可筛选、搜索、暂停滚动，点「切换到开发者 JSON」查看决策、驱动匹配和耗时 |
| 上次是否有改善 | 「历史加速对比」左侧选一次会话，右侧显示三组对比和完整分页日志。长时间运行可点「刷新历史」 |
| 为什么没切 DNS、哪些驱动项被跳过 | 选定历史记录后点「查看诊断」，或直接进「调试诊断报告」查看最近会话。报告包含 P50 / P90 / P99 和异常栈，可选复制或另存 Markdown |

日志先脱敏再显示，不需要联网查看或导出。实时窗口保留近期记录，完整会话按行保存在 `data/logs/sessions`，索引在 `data/logs/history.json`。采样会话最多 30 次、总计不超过 20 MiB，单次超长会话保留开头与近期记录。不会上传日志、记录凭据、Cookie 或认证跳转链接。报告仍含网络名称和 DNS 地址，分享前请核对。程序只在手动启动后运行，不配置开机自启。

## 掉线、下载和其他工具

**只想在后台提醒**时，先关闭主窗口，在程序目录的 PowerShell 里运行 `.\CampusNetKit.exe --keepalive`。用 `.\CampusNetKit.exe --stop-keepalive` 停止。源码版可双击 `Start-KeepAlive.vbs` 和 `Stop-KeepAlive.bat`。同一目录只运行一份守护。状态变化写在 `data/keeper.log`，日志不会记录认证网址。

检测到认证页后，点「立即打开登录页」或状态卡上的「打开登录页」。请先核对学校或热点的登录地址。点「稍后提醒」后，持续未登录时约 5 分钟后再提醒。重新联网会重置提醒。若找不到跳转地址，会打开微软的联网检测页来触发认证。无法联网时请先检查网线、Wi-Fi 或飞行模式。

**大文件防断流下载**支持粘贴 HTTP(S) 文件直链、选择已有目录、查看速度和暂停。再用相同链接和目录点击「开始 / 继续下载」即可尝试续传。保留同名的 `.part` 和 `.state`。不支持分块或缺少可靠文件版本依据时会从头下载。已有同名成品不会被覆盖。

**高级工具**集中提供以下选项。

| 工具 | 使用提示 |
| --- | --- |
| 游戏模式 | 仅按需开启，单独备份。在高丢包网络可能增加重传和延迟。再次进入这里点「关闭游戏模式」恢复。 |
| 无线信道与热点 | 看同名热点、信道和信号强度。信号越接近 0 dBm 越强，热点数量不能直接代表拥塞程度。 |
| 后台占网排查 | 在资源监视器的「网络」页按总字节数排序。不会结束进程或关闭传递优化服务。 |
| 防自动跳网 | 先停止持续加速，连接想保留的 Wi-Fi，点「一键开启」。当前无线网卡上的其它自动连接配置会改为手动，离开后可能要手动选网。点「恢复其它 Wi-Fi 自动连接」撤销。此功能不能锁定同名网络内的某个 AP。 |
| 路径 MTU 探测 | 只测量数据包大小，不会修改系统 MTU。 |
| 创建桌面快捷方式 | 生成「CampusNetKit 一键网络加速」，指向当前目录的无黑框入口。移动文件夹后需重新创建。 |
| 历史快照 | 按日期、时间和操作类型选中备份，点「恢复所选快照」。单独的后台代理保护可选「代理保护」记录恢复，请先关闭代理保护开关。 |

## 加速和恢复怎么工作

1. 按已连接的 IPv4 默认路由与接口的综合跃点数选择网卡。检测到需要认证或离线时等待恢复。持续模式只在初次开启、换网或唤醒重查发现差异时调整网卡，稳定期间不会定时写入驱动。多同名热点优先考虑无线稳定性和 5 GHz，普通 Wi-Fi 和热点保留漫游及频段偏好。无线稳定预设（`stable`）与均衡预设（`balanced`）均尝试将当前电源方案的交流供电（AC）和电池供电（DC）无线节能索引设为 0（最高性能）。已为 0 或不受支持的项会跳过。电池续航可能缩短。按电源方案分别备份两项变更前的原值，智能加速的加密基线在 `data/smart_session.json`，手动调优使用该次快照。有线仅调节受支持的节能以太网、收发缓冲和通用 TCP 设置。虚拟或未知接口跳过物理驱动与 DNS 调整。热点判断有局限，多热点也可能来自家庭组网。
2. DNS 只在当前主解析器中位数超过 60 毫秒或有丢包、候选公共解析器三次都成功且中位数快至少 20 毫秒时切换。持续模式连续三轮超时或超过 120 ms 时先刷新缓存，第四轮仍慢且联网正常时重新排名。若此时主 DNS 完全超时，候选需三次全成功且中位数不超过 100 ms。重选后冷却 5 分钟。保留原 DHCP 和已有 DNS 作为备用，但首选返回「域名不存在」时系统不一定尝试备用。设置跟随网卡跨网络保留。
3. 只自动关闭反复握手失败、直连正常的本机静态回环代理，保留原地址。守护要求连续三轮满足条件。可用代理、PAC、远端代理和状态不明的代理不会被自动清除。手动深度清理是独立命令。
4. 加速前后的测速分别对网关和固定外网目标发送 20 包。单个测点可能限制响应。延迟、抖动和丢包越低通常越好。网关稳定、外网丢包时，建议换时段复测。
5. 持续模式会按网卡分别记录每个设置第一次修改前的值。写入前将原值用 Windows 当前用户的 DPAPI 加密，保存时间戳快照，并在 `data/smart_session.json` 保留本次基线。历史快照只保留最近 10 份，基线独立保留。恢复时按相反顺序撤销，成功后移除本次标记，重复恢复不会再次修改系统。恢复失败会保留基线供重试。请用同一台电脑、同一 Windows 账户操作。
6. 「恢复默认」指恢复本次智能加速前的设置。游戏模式、防自动跳网、独立守护的代理保护和手动命令各自管理。专用基线与普通快照都绑定本机和当前 Windows 账户。历史列表只显示能用通用回滚恢复的操作。

## 恢复默认与卸载说明

1. 暂停手动测试，停止独立守护，点主界面「停止并恢复默认」或「一键恢复默认」。原先使用管理员权限写入时，请用同一账户完成授权。
2. 在「高级工具」中关闭已开启的游戏模式，点「恢复其它 Wi-Fi 自动连接」（或 `ap --restore-calm`）。恢复会查找原无线网卡，跳过已删配置以及原本就是手动连接的配置。网卡不可用时先重新接入再恢复。
3. **如果手动用过 `qos` 或 `cc`，彻底还原系统或卸载前，请分别执行 `qos --remove` 和 `cc --restore`**。在程序目录的 PowerShell 中依次运行下列命令，等待上一个完成。源码版把可执行文件名换成 `python campus_netkit.py`。

```powershell
.\CampusNetKit.exe qos --remove
.\CampusNetKit.exe cc --restore
```

4. 手动改过 DNS、驱动或代理时，按变更的逆序在「高级工具 → 历史快照」中恢复对应操作。独立守护关闭的坏代理可找「代理保护」。手动变更应在快照轮换前撤销。若有失败或归属冲突，保留整个目录和 `data`，先检查实际设置，确认恢复后再退出。
5. 确认不再需要日志和快照后，移除桌面快捷方式和程序目录即可。不要提前删除或混用不同副本的 `data`。

## 开发者 · 源码运行与本地打包

源码可用 Windows Python 3.8+（含 Tk）运行，无需第三方运行库。双击 `Start-CampusNetKit.vbs`，或运行 `python campus_netkit.py`。弹窗可将经校验的新版 EXE 另存到指定目录，源码不会被替换。更新 Git 工作副本可使用 `git pull --ff-only`。

只在构建机安装 PyInstaller。建议使用 64 位 Python 3.11，执行以下命令。

```powershell
python -m pip install "pyinstaller>=6.9,<7"
python selftest.py
python build_exe.py
```

`CampusNetKit.spec` 定义单文件、无控制台构建，仅打包应用代码、运行库和 `scripts/win_tune.ps1` 等必要资源。发布时同时上传 `dist/CampusNetKit.exe`、`dist/SHA256SUMS.txt` 和 `dist/update.json`。清单自动读取 `.github/releases/v版本号.md` 中的说明。构建工作目录、虚拟环境和本机数据不要提交。参见 [PyInstaller 运行时路径](https://pyinstaller.org/en/stable/runtime-information.html)。

## 开发者 · 在 GitHub 发布新版本

首次使用先创建自己的 GitHub 仓库，初始化本地 Git 并配置 `origin`，确认仓库允许 Actions 写入 Releases。将 `core/version.py` 中的 `GITHUB_REPO` 改成实际的 `用户名/仓库名`。若仍为默认占位符，Actions 会仅在构建时注入当前仓库名。

每次发布先把同一文件里的 `APP_VERSION` 改为新版本，补充对应版本的发布说明，确认新增的源码和测试都已加入 Git。下例以 `1.0.3` 为例，提交前请检查暂存清单，避免提交个人数据和构建目录。

```powershell
git add -- core scripts .github README.md campus_netkit.py gui_app.py selftest.py CampusNetKit.spec build_exe.py
git diff --cached --stat
git commit -m "Release v1.0.3"
git tag v1.0.3
git push origin HEAD v1.0.3
```

首次提交或有新文件时，先用 `git add` 将需要发布的文件加入版本控制，确认包含 `.github/workflows/release.yml`。也可在 GitHub 的 Actions → Windows Release → Run workflow 手动执行。工作流检查标签和版本一致性，运行自测，构建并验证 EXE 及哈希，再创建或更新对应 Release。使用新的版本号以避免覆盖同名发布文件。预发布标签会标为预发布，应用优先读取最新正式版的清单，必要时回退到 [GitHub 最新正式版接口](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)。

## 命令行（可跳过）

在工具文件夹的地址栏输入 `powershell` 后按回车。可运行 `python campus_netkit.py --help`，或使用下面的 BAT 入口自动查找 Python。带参数时保留进阶命令的结构化输出。

```powershell
python campus_netkit.py --version
python campus_netkit.py check-update
python campus_netkit.py --keepalive
python campus_netkit.py --stop-keepalive
python campus_netkit.py boost --watch --interval 12
python campus_netkit.py logs
python campus_netkit.py report
.\Start-CampusNetKit.bat env
.\Start-CampusNetKit.bat probe
.\Start-CampusNetKit.bat --pmtu --target 223.5.5.5
.\Start-CampusNetKit.bat wifi
.\Start-CampusNetKit.bat activity --live
.\Start-CampusNetKit.bat proxy
.\Start-CampusNetKit.bat dns
.\Start-CampusNetKit.bat tune
.\Start-CampusNetKit.bat snapshots
.\Start-CampusNetKit.bat fetch "https://mirrors.tuna.tsinghua.edu.cn/ubuntu/dists/jammy/InRelease" -o InRelease.demo -j 4 -k 256
```

以下参数按需单独使用，写入命令不再询问菜单确认。

| 参数 | 用途 |
| --- | --- |
| `boost --watch` | 持续加速，Ctrl+C 停止并尝试恢复。可加 `--interval 15` 指定 5 至 300 秒。需要全自动写入时先以管理员身份打开终端 |
| `logs`、`report 会话ID` | 查看历史、打印脱敏报告。会话 ID 取自 `logs`，省略时显示最近一份 |
| `boost`、`restore` | 原有单次智能加速、幂等恢复 |
| `login` | 打开浏览器，手动完成认证 |
| `keepalive`、`stop` | 启动或停止守护。可加 `--no-fuse` 禁用代理保护，或加 `--once` 仅检查一轮 |
| `dns --apply`、`dns --dhcp` | 手动应用测速排名或还原自动获取，手动优选不使用智能加速的延迟阈值 |
| `tune --preset stable --apply` | 手动应用稳定预设，均衡预设为 `balanced` |
| `clean --apply` | 深度清理用户代理、PAC、WinHTTP、系统和用户代理环境变量。确认不依赖这些设置再执行 |
| `rollback 快照名` | 从历史记录还原指定设置，名称不带 .json。无名称会选择最新快照，恢复前也产生备份。撤销智能加速请使用 `restore` |
## 进阶命令行工具（试验性）

以下功能只在手动请求时执行，不参与默认一键加速。示例参数前加 `.\CampusNetKit.exe` 或 `python campus_netkit.py`。先查看现状，再决定是否试用。涉及 QoS 和 TCP 写入或恢复时会按需申请同一账户的 UAC 授权。无控制台 EXE 在没有输出流时会弹窗反馈结果。

| 参数 | 行为和恢复方式 |
| --- | --- |
| `qos` | 查看本机同名策略及当前 Internet 模板算法 |
| `qos --apply` | 尝试创建默认匹配策略 `CampusNetKit-WMM`，DSCP 46、802.1p 6、网络配置文件 All。已有同名策略不覆盖 |
| `qos --remove` | 仅在本工具有创建记录、名称和策略指纹一致时移除。旧版未记归属的策略需由原管理员核实，程序不会代删 |
| `cc` | 查看 Windows 各 TCP 模板的拥塞控制算法 |
| `cc --set ctcp`、`cc --set cubic` | 只允许这两种试验目标，影响本机 Internet 模板。系统版本或组策略可能拒绝修改 |
| `cc --restore` | 恢复第一次改动前的算法。连续切换不覆盖基线，恢复成功后清除标记 |
| `ap --list` | 列出同 SSID 可见接入点，按信号与同信道数排序。可加 `--min-dbm -78` |
| `ap --bssid 02:00:00:00:00:01` | 用列表中的实际 BSSID 替换示例，请求连接指定 AP |
| `ap --bench --top 3 --count 8` | 依次重连候选 AP，比较网关延迟、P95 和丢包，尝试重连评分最佳者 |
| `ap --watch --interval 20` | 连续两轮网关质量劣化时重新选 AP。可加 `--cycles 3` 限制轮数，Ctrl+C 停止 |
| `ap --calm`、`ap --restore-calm` | 与「高级工具」的防自动跳网和恢复操作相同，只修改本机配置的连接模式 |

**实际边界**

- QoS 标记仅影响本机上行和本机发出的 ACK，不控制 AP 下行队列。能否进入 WMM 语音队列、获得优先调度取决于网卡驱动、Windows 网络策略和 AP 策略。部分 AP 会清除 DSCP 标记或忽略客户端优先级。请遵守所在网络的管理规定。
- CTCP 与 CUBIC 在不同丢包模型下表现各异，建议实测对比后再决定是否保留。请在相同网络、时段和目标下比较新建 TCP 连接的吞吐及延迟。仅凭 ICMP 不能判定 TCP 或 WMM 的效果。
- `qos`、`cc` 和防跳网分别使用 `-qos`、`-cc`、`-calm` 加密快照及独立恢复记录，不走通用 `rollback`。前两项的变更前后值和结果写入 `data/logs/experiments.jsonl`，只在本机保留，无法核实的值记为空。该日志能确认设置状态，不能证明性能改善。
- 切换 AP 会暂时断网。驱动可能忽略请求，最终连接以实际 BSSID 为准。防跳网通过 [Windows 无线配置接口](https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/nf-wlanapi-wlangetprofile) 读取模式，并用 [netsh wlan](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/netsh-wlan) 修改连接模式，不导出密码。

## 排错与自测

- **双击打不开**。EXE 版请核对文件哈希和系统架构，确认解压临时目录与应用目录可写。源码版可用 `Start-CampusNetKit.bat` 查看报错，或执行 `python campus_netkit.py --menu`。
- **无线信息不全**。在 Windows 的「隐私和安全性 → 位置」中检查桌面应用权限。扫描不可用时采用保守的均衡策略。VPN 接管默认路由时主界面可能显示虚拟接口。
- **认证页没有弹出**。点刷新重新检测。部分学校放行联网检测站点，浏览器仍可手动访问学校官方认证页。旧版凭据导入已移除，程序不再读取旧的 `data/portal.json`，若存在可自行删除。
- **测试**。运行 `python selftest.py`，无需管理员权限。测试使用本地回环和临时目录，Windows 额外模拟驱动及配置写入，验证快照与回滚。不会对真实网卡执行调优。
- **来源**。保留原 weaklink（N / DeepSeek，MIT）的直连下载和握手检测，参考 [XiaomingCampusNetToolkit](https://github.com/xm2284/XiaomingCampusNetToolkit) 的驱动匹配与快照设计。当前无线连接通过 Windows [WlanQueryInterface](https://learn.microsoft.com/en-us/windows/desktop/api/Wlanapi/nf-wlanapi-wlanqueryinterface) 识别，BSSID 选择使用 [WlanConnect](https://learn.microsoft.com/en-us/windows/desktop/api/wlanapi/nf-wlanapi-wlanconnect)（`core/wifi_pin.py`）。 链路与信号使用 Windows [接口计数器](https://learn.microsoft.com/en-us/windows/win32/api/netioapi/ns-netioapi-mib_if_row2) 和 [无线查询接口](https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ne-wlanapi-wlan_intf_opcode)，路由变化通过 [IPv4 路由表](https://learn.microsoft.com/en-us/windows/win32/api/ipmib/ns-ipmib-mib_ipforwardrow) 检测。
