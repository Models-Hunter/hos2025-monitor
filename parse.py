import json
import re
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent
DOWNLOADS = ROOT / "downloads"
DATA = ROOT / "data"

PROJECTS = {
    "KaiYeung": "啟陽苑",
    "WuiHei": "匯熙苑",
    "YingFai": "影輝苑",
    "LongFung": "朗風苑",
    "YuFung": "裕豐苑"
}

EXPECTED_BLOCKS = {
    "KaiYeung": 2,
    "WuiHei": 2,
    "YingFai": 2,
    "LongFung": 4,
    "YuFung": 4
}

def read_text(path):
    return path.read_text(
        encoding="utf-8-sig",
        errors="replace"
    )

def parse_status(path):
    text = read_text(path)

    count = re.search(
        r"剩餘單位數目\s*[:：]\s*(\d+)",
        text
    )

    updated = re.search(
        r"最後更新日期\s*[:：]\s*([^\n]+)",
        text
    )

    block = re.search(
        r"-([a-z])-text\.txt$",
        path.name,
        re.I
    )

    if not count or not block:
        raise ValueError(
            f"Cannot parse {path.name}"
        )

    section = re.search(
        r"以下為未售單位\s*[:：](.*?)(?:以下為已售單位|The following|$)",
        text,
        re.S
    )

    units = []

    if section:
        matches = re.findall(
            r"(\d+)\s*樓\s*單位\s*(\d+)",
            section.group(1)
        )

        units = [
            {"floor": f, "unit": u.zfill(2)}
            for f, u in sorted(
                set(matches),
                key=lambda x: (
                    int(x[0]), int(x[1])
                )
            )
        ]

    remaining = int(count.group(1))

    return {
        "block": block.group(1).upper(),
        "updated": (
            updated.group(1).strip()
            if updated else None
        ),
        "remaining": remaining,
        "units": units,
        "verified": len(units) == remaining,
        "source": str(path.relative_to(ROOT))
    }

def parse_transactions(path):
    text = read_text(path)

    pattern = re.compile(
        r"(?m)^\s*(\d+)\s+"
        r"(\d{2}-\d{2}-\d{4})\s+"
        r"(?:(\d{2}-\d{2}-\d{4}|-)\s+)?"
        r"([A-Z])\s*座\s+"
        r"BLOCK\s+\4\s+"
        r"(\d+)\s+(\d+)\s+"
        r"([\d,]+\.\d{2})",
        re.I
    )

    records = {}

    for m in pattern.finditer(text):
        serial, date, cancel, block, floor, unit, price = m.groups()

        records[serial] = {
            "serial": int(serial),
            "date": date,
            "cancelled": (
                cancel if cancel not in (None, "-")
                else None
            ),
            "block": block.upper(),
            "floor": floor,
            "unit": unit.zfill(2),
            "price": float(price.replace(",", ""))
        }

    return sorted(
        records.values(),
        key=lambda x: x["serial"]
    )

def main():
    DATA.mkdir(exist_ok=True)

    output = {
        "generated_at": datetime.now(
            timezone(timedelta(hours=8))
        ).isoformat(),
        "projects": []
    }

    for key, name in PROJECTS.items():
        folder = DOWNLOADS / key
        blocks = []
        transactions = []
        warnings = []

        for path in sorted(
            folder.glob("status-*-text.txt")
        ):
            try:
                result = parse_status(path)
                blocks.append(result)

                if not result["verified"]:
                    warnings.append(
                        f"{path.name}: unit count mismatch"
                    )

            except Exception as exc:
                warnings.append(str(exc))

        for path in sorted(
            folder.glob("transactions-*.txt")
        ):
            transactions.extend(
                parse_transactions(path)
            )

        complete = (
            len(blocks) == EXPECTED_BLOCKS[key]
            and all(b["verified"] for b in blocks)
        )

        if not complete:
            warnings.append(
                "Sales status requires verification"
            )

        if not transactions:
            warnings.append(
                "No transaction rows parsed"
            )

        remaining = (
            sum(b["remaining"] for b in blocks)
            if complete else None
        )

        project = {
            "id": key,
            "name": name,
            "remaining": remaining,
            "verified": complete,
            "blocks": blocks,
            "transactions": transactions,
            "transaction_count": len(transactions),
            "transactions_verified": False,
            "warnings": warnings
        }

        output["projects"].append(project)

        print(
            name,
            "Remaining:", remaining,
            "Transactions parsed:", len(transactions),
            "Verified:", complete
        )

        for warning in warnings:
            print("WARNING:", warning)

    target = DATA / "dashboard.json"

    target.write_text(
        json.dumps(
            output,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    print("Dashboard data saved:", target)

if __name__ == "__main__":
    main()
