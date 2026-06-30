#!/bin/zsh
cd "$(dirname "$0")"
if [ -x /opt/anaconda3/bin/python ]; then
  /opt/anaconda3/bin/python -u scripts/configure_oss.py
else
  python3 -u scripts/configure_oss.py
fi
echo
echo "按回车关闭窗口"
read
