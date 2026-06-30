#!/bin/zsh
# 会意一键安装：复制完整运行目录，并把 会意.app 安装到「应用程序」
set -e

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_ROOT="/Applications/会意本地版"
DEST_DIR="$INSTALL_ROOT/huiyi_v5_mvp"
DEST_APP="/Applications/会意.app"

echo "会意 · 一键安装"
echo "================"

if [ ! -f "$SRC_DIR/scripts/desktop_shell.py" ]; then
  echo "❌ 没有找到运行脚本：$SRC_DIR/scripts/desktop_shell.py"
  echo "请确认安装脚本位于 huiyi_v5_mvp 目录内。"
  read -k 1 -s "?按任意键关闭窗口"
  exit 1
fi

if [ "$SRC_DIR" != "$DEST_DIR" ]; then
  echo "正在复制完整运行目录到：$DEST_DIR"
  rm -rf "$INSTALL_ROOT"
  mkdir -p "$INSTALL_ROOT"
  cp -R "$SRC_DIR" "$DEST_DIR"
  find "$DEST_DIR" -name ".DS_Store" -delete 2>/dev/null || true
  find "$DEST_DIR" -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true
else
  echo "检测到已在安装目录内，跳过运行目录复制。"
fi

if [ ! -d "$DEST_DIR/会意.app" ]; then
  echo "❌ 没有找到 $DEST_DIR/会意.app"
  read -k 1 -s "?按任意键关闭窗口"
  exit 1
fi

echo "正在安装应用入口到：$DEST_APP"
rm -rf "$DEST_APP"
cp -R "$DEST_DIR/会意.app" "$DEST_APP"
chmod +x "$DEST_APP/Contents/MacOS/会意"
xattr -dr com.apple.quarantine "$DEST_APP" "$DEST_DIR" 2>/dev/null || true

echo "✅ 安装完成"
echo "运行目录：$DEST_DIR"
echo "应用入口：$DEST_APP"
echo
echo "正在打开会意…"
open "$DEST_APP" || {
  echo "⚠️ 系统仍拦截。请到 系统设置 → 隐私与安全性 → 最下方点「仍要打开」。"
}
echo
echo "提示：首次在新电脑运行前，请按说明配置 .env，并安装 requirements.txt 里的依赖。"
open -R "$DEST_APP"

read -k 1 -s "?按任意键关闭窗口"
echo
