#!/usr/bin/env python3
"""Launcher for the OpenLaw MCP server. Works from any directory."""
import sys
from pathlib import Path

pkg_dir = str(Path(__file__).resolve().parent)
if pkg_dir not in sys.path:
    sys.path.insert(0, pkg_dir)

from openlaw_mcp.server import main
main()
