#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行开户（零知识架构下账号只能由「有密码的一侧」创建）。

为什么没有「服务端加用户」：
    ClipSync 是零知识设计 —— 密码永远不上传，服务端只存 auth_key 的散列和
    「被密码派生的主密钥包住的 DEK」。也就是说**建号这件事必须有密码在场**，
    服务端自己算不出来。所以 clipsync_admin.py 里没有 user-add，开户得用本脚本
    （或客户端里的注册入口）。

用法：
    # 本机调试（HTTP，仅 127.0.0.1 可用）
    python tools/register_user.py --url http://127.0.0.1:8787 --insecure \
        --user rex --token <邀请码>

    # 正式环境（HTTPS + 自建 CA）
    python tools/register_user.py --url https://clip.example.com \
        --ca ./tls/ca.pem --pin <服务端证书指纹> --user rex --token <邀请码>

    # 不想在命令行里打密码：省略 --password，会交互式提示（不回显）
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))

from clipsync_core.client import ClipSyncClient  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="给 ClipSync 服务端开一个账号")
    ap.add_argument("--url", required=True, help="服务端地址，例如 https://clip.example.com")
    ap.add_argument("--user", required=True, help="用户名（3-32 位小写字母/数字/._-）")
    ap.add_argument("--password", default="", help="密码；省略则交互式输入")
    ap.add_argument("--token", default="", help="服务端的注册邀请码（registration_token）")
    ap.add_argument("--ca", default="", help="CA 证书文件（自建 CA 时用）")
    ap.add_argument("--pin", action="append", default=[], help="服务端证书 SHA-256 指纹，可多次给")
    ap.add_argument("--insecure", action="store_true", help="允许明文 HTTP（仅限本机调试）")
    args = ap.parse_args(argv)

    url = args.url.strip().rstrip("/")
    password = args.password or getpass.getpass("密码：")
    if not password:
        print("密码不能为空", file=sys.stderr)
        return 2
    if not args.password:
        again = getpass.getpass("再输一次：")
        if again != password:
            print("两次输入不一致", file=sys.stderr)
            return 2

    client = ClipSyncClient(url, cafile=args.ca or None, pins=list(args.pin),
                            allow_insecure_http=args.insecure)
    try:
        info = client.server_info()
        print(f"服务端：{info.name} v{info.version}（协议 {info.protocol}）")
        if not info.allow_registration:
            print("这个服务端关闭了自助注册，只能由管理员在服务器上开户。", file=sys.stderr)
            return 3
        need_token = bool(info.require_registration_token)
        if need_token and not args.token:
            print("这个服务端要求邀请码：请用 --token <邀请码> 再试一次。", file=sys.stderr)
            return 3
        state = client.register(args.user, password, token=args.token or None)
        print(f"开户成功：{state.username}（user_id={state.user_id}）")
        print("现在可以在客户端里用同样的用户名 / 密码登录了。")
        return 0
    except Exception as e:                                  # noqa: BLE001
        print(f"开户失败：{e}", file=sys.stderr)
        return 1
    finally:
        try:
            client.session.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
