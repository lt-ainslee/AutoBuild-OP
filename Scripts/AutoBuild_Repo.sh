#!/bin/bash
# 汇总本次编译的全部 ipk, 生成索引并签名, 供 NAS 软件库使用
# 用法: AutoBuild_Repo.sh <OpenWrt 源码目录> <输出目录>
# 签名使用本次编译的 key-build, 对应公钥已由 base-files 写入固件
set -euo pipefail

WORK="$(cd "$1" && pwd)"
mkdir -p "$2"
OUT="$(cd "$2" && pwd)"
[[ -z "$(ls -A "${OUT}")" ]] || { echo "输出目录不为空: ${OUT}"; exit 1; }

export MKHASH="${WORK}/staging_dir/host/bin/mkhash"
USIGN="${WORK}/staging_dir/host/bin/usign"
for f in "${MKHASH}" "${USIGN}" "${WORK}/key-build" "${WORK}/scripts/ipkg-make-index.sh"
do
	[[ -s ${f} ]] || { echo "缺少文件: ${f}"; exit 1; }
done

find "${WORK}/bin/packages" "${WORK}/bin/targets" -name '*.ipk' -exec cp -f {} "${OUT}/" \;
cd "${OUT}"
ls ./*.ipk > /dev/null

"${WORK}/scripts/ipkg-make-index.sh" . 2> /dev/null > Packages.manifest
grep -vE '^(Maintainer|LicenseFiles|Source|SourceName|Require|SourceDateEpoch)' Packages.manifest > Packages
rm -f Packages.manifest
# 与 OpenWrt package/Makefile 一致: 规避 usign 的 SHA-512 填充问题
case "$(((64 + $(stat -L -c%s Packages)) % 128))" in
110 | 111)
	printf '\n\n' >> Packages
;;
esac
gzip -9nc Packages > Packages.gz
"${USIGN}" -S -m Packages -s "${WORK}/key-build"
[[ -s Packages.sig ]]
echo "软件包数量: $(grep -c '^Package:' Packages), 总大小: $(du -sh . | cut -f1)"
