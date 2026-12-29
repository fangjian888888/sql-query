#!/usr/bin/env python3
"""
日志归档脚本
职责：
- 定期归档旧日志到 data/archive/YYYY-MM/
- 归档后的清理机制：移动而非复制
- 归档的验证机制：文件存在性检查
- 归档失败的恢复机制：快速失败
- 归档失败的检测机制：返回值检查

触发机制：手动触发（管理员每月 1 号运行归档脚本）
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = _ROOT / "data"
ARCHIVE_DIR = _ROOT / "data" / "archive"


def get_current_month() -> str:
    """获取当前月份（YYYY-MM）"""
    return datetime.now(timezone.utc).strftime("%Y-%m")


def get_log_files() -> list[Path]:
    """获取所有日志文件"""
    return list(DATA_DIR.glob("*.log"))


def archive_logs(dry_run: bool = False) -> bool:
    """
    归档日志文件
    
    Args:
        dry_run: 干跑模式，只输出将要执行的操作，不实际执行
    
    Returns:
        归档是否成功
    """
    current_month = get_current_month()
    archive_month_dir = ARCHIVE_DIR / current_month
    
    log_files = get_log_files()
    if not log_files:
        print("没有找到日志文件")
        return True
    
    print(f"找到 {len(log_files)} 个日志文件")
    
    if dry_run:
        print(f"\n[DRY RUN] 将执行以下操作:")
        print(f"  创建目录: {archive_month_dir}")
        for log_file in log_files:
            target = archive_month_dir / log_file.name
            print(f"  移动: {log_file} → {target}")
        return True
    
    # 创建归档目录
    try:
        archive_month_dir.mkdir(parents=True, exist_ok=True)
        print(f"✓ 创建目录: {archive_month_dir}")
    except Exception as e:
        print(f"[ERROR] 创建目录失败: {e}", file=sys.stderr)
        return False
    
    # 移动日志文件
    success = True
    for log_file in log_files:
        target = archive_month_dir / log_file.name
        try:
            shutil.move(str(log_file), str(target))
            print(f"✓ 移动: {log_file.name} → {current_month}/")
        except Exception as e:
            print(f"[ERROR] 移动失败: {log_file.name} → {e}", file=sys.stderr)
            success = False
            # 快速失败：遇到错误立即退出，不继续执行
            break
    
    # 验证：检查源文件是否已删除
    if success:
        for log_file in log_files:
            if log_file.exists():
                print(f"[ERROR] 验证失败: {log_file.name} 仍存在", file=sys.stderr)
                success = False
                break
    
    return success


def main():
    parser = argparse.ArgumentParser(description="日志归档脚本")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="干跑模式，只输出将要执行的操作，不实际执行",
    )
    
    args = parser.parse_args()
    
    print("=" * 60)
    print("日志归档脚本")
    print("=" * 60)
    
    current_month = get_current_month()
    print(f"当前月份: {current_month}")
    print(f"归档目录: {ARCHIVE_DIR / current_month}")
    
    success = archive_logs(args.dry_run)
    
    if success:
        print("\n✓ 归档完成")
    else:
        print("\n[ERROR] 归档失败", file=sys.stderr)
    
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
