# -*- coding: utf-8 -*-
"""入口启动器。

systemd (fn-webapp.service) 与 Tailscale Funnel 都固定指向本文件与 8080 端口，
因此保留此入口稳定不变，实际实现位于 backend/ 中。
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "backend"))

from server import main  # noqa: E402

if __name__ == "__main__":
    main()
