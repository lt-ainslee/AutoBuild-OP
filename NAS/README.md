# NAS 私人软件库

GitHub Actions 编译并签名软件包，NAS 定时拉取，路由器通过 `opkg` 从内网安装。

```
GitHub 编译并签名 ──(NAS 每小时主动拉取)──> NAS (nginx) ──> 路由器 opkg install
```

## 工作方式

- `x86_64` / `x86_64-Mini` 编译成功后，`Scripts/AutoBuild_Repo.sh` 汇总全部 ipk，生成索引并签名，上传为 Artifact `opkg-repo-<版本>`。
- 固件内置 `/etc/opkg/private-feeds.conf`，只指向**与自身同一次编译**的目录，因此内核模块一定匹配。
- 签名密钥每次编译随机生成，公钥随固件写入，私钥随编译机销毁，不需要保管。
- NAS 只拉取本仓库 `master` 分支上成功的编译，校验摘要和每个 ipk 的 SHA256 后才切换；签名由路由器校验。

## 部署

1. 创建 [fine-grained token](https://github.com/settings/personal-access-tokens/new)：Repository access 只选 `AutoBuild-OP`，Permissions 只给 **Actions: Read-only**。
2. 把 `NAS` 目录复制到 NAS，然后：

   ```sh
   cd NAS
   cp .env.example .env && chmod 600 .env   # 填写 GITHUB_TOKEN
   mkdir -p data                            # 所有者需与 PUID/PGID 一致
   docker compose up -d
   docker compose logs -f sync
   ```

3. 浏览器打开 `http://10.10.1.10:8090`，应能看到版本目录。

地址或端口有变时，同时修改 `.env` 和 `Scripts/AutoBuild_DiyScript.sh` 中的 `Default_Repo_URL`，并重新编译固件。

## 路由器使用

```sh
opkg update
opkg install tailscale
```

只编译、不装入固件的软件包列在 `Configs/x86_64` 末尾（`=m`），增减后重新编译即可。

## 注意

- 默认保留最近 5 个版本。**路由器正在使用的版本要写进 `.env` 的 `PINNED`**，否则长期不升级时它的目录会被清理。当前版本名见路由器上的 `/etc/opkg/private-feeds.conf`。
- Artifact 保留 90 天，NAS 需在此期间完成拉取。
- 仓库是公开的，登录 GitHub 的人都能下载 Artifact，不要把私密内容编译进软件包。
- GitHub token 到期后同步会停止，`docker compose logs sync` 会显示 401。

## 设计取舍

- **GitHub 推送到 NAS**：需要把 NAS 暴露到公网，未采用。
- **NAS 作为 self-hosted runner**：公开仓库的 fork PR 可能借此执行代码，未采用。
- **固定签名密钥**：固件与软件库一一对应，没有必要，还要额外保管私钥，未采用。

测试：`python3 -m unittest discover -s NAS`
