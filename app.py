# server/app.py
from __future__ import annotations

import os
import json
import logging
import sqlite3
import time
import random
from typing import List
from datetime import datetime

from flask import Flask, request, jsonify
from flask_cors import CORS

# ========= 설정 =========
DB_PATH = os.environ.get("DICOM_DB_PATH", "/opt/dicom/data/dicom_meta.db")

app = Flask(__name__)
CORS(app)

# 로깅
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app.logger.setLevel(logging.INFO)

# ========= 유틸 =========
def now_iso() -> str:
    """서버 로컬 타임존 기준 ISO8601 문자열"""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")

def print_metadata(metadata):
    amount = random.uniform(0.5, 0.9)
    time.sleep(amount)

def ensure_table_exists():
    """
    테이블이 없을 때만 '최소 스키마'를 생성합니다.
    이후의 ADD/DROP은 sqlite3로 직접 수행하세요.
    서버는 실제 존재하는 컬럼만 자동으로 사용합니다.
    """
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dicom_metadata(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now', 'localtime')),
                source TEXT,
		instance_number TEXT,
                study_instance_uid TEXT,
                series_instance_uid TEXT,
                sop_instance_uid TEXT,
                patient_id TEXT,
                modality TEXT,
                study_date TEXT,
                series_description TEXT,
                raw_json TEXT NOT NULL
                -- 추가 컬럼은 운영에서 자유롭게 ALTER TABLE로 추가 가능
            );
            """
        )
        conn.commit()


def get_column_names(conn: sqlite3.Connection, table: str) -> List[str]:
    cur = conn.execute(f"PRAGMA table_info({table});")
    return [r[1] for r in cur.fetchall()]


def pick_existing(all_cols: List[str], preferred: List[str]) -> List[str]:
    """
    preferred 목록에서 실제 존재하는 컬럼만 순서 유지하여 선택.
    id/created_at이 있으면 항상 앞에 배치.
    """
    s = set(all_cols)
    out = [c for c in preferred if c in s]
    if "id" in s and "id" not in out:
        out.insert(0, "id")
    if "created_at" in s and "created_at" not in out:
        out.insert(1, "created_at")
    return out


# 앱 기동 시 1회만 최소 스키마 보장
ensure_table_exists()


# ========= 라우트 =========
@app.route("/health", methods=["GET"])
def health():
    return jsonify(ok=True, time=now_iso())


@app.route("/api/dicom/metadata", methods=["POST"])
def ingest_metadata():
    """
    Streamlit 등에서 전송한 메타데이터(JSON)를 적재.
    - DB 실제 컬럼만 자동 선별하여 INSERT
    - 응답 및 로그에 수신/DB 기록 시간을 포함
    """
    payload = request.get_json(silent=True) or {}
    meta = payload.get("metadata") or {}
    source = payload.get("source", "unknown")
    
    print_metadata(payload)

    server_received_at = now_iso()  # 서버 수신 시각

    # 우리가 넣고 싶은 후보 값들 (키 이름 = DB 컬럼명)
    candidate = {
        "source": source,
        "study_instance_uid": meta.get("StudyInstanceUID"),
        "series_instance_uid": meta.get("SeriesInstanceUID"),
        "sop_instance_uid": meta.get("SOPInstanceUID"),
        "patient_id": meta.get("PatientID"),
        "modality": meta.get("Modality"),
        "study_date": meta.get("StudyDate"),
        "series_description": meta.get("SeriesDescription"),
        # 운영에서 컬럼을 추가했다면, 여기 한 줄만 보태면 자동 사용됩니다.
        "instance_number": meta.get("InstanceNumber"),
        "raw_json": json.dumps(meta, ensure_ascii=False),
    }

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cols = set(get_column_names(conn, "dicom_metadata"))

        # 실제 DB에 존재하는 컬럼만 선별
        keys = [k for k in candidate.keys() if k in cols]
        vals = [candidate[k] for k in keys]

        placeholders = ", ".join(["?"] * len(keys))
        col_list = ", ".join(keys)

        cur = conn.cursor()
        cur.execute(f"INSERT INTO dicom_metadata ({col_list}) VALUES ({placeholders})", vals)
        conn.commit()
        new_id = cur.lastrowid

        # created_at 컬럼이 있으면 방금 값 조회
        db_created_at = None
        if "created_at" in cols:
            cur.execute("SELECT created_at FROM dicom_metadata WHERE id=?", (new_id,))
            row = cur.fetchone()
            db_created_at = row["created_at"] if row else None

    # 서버 로그: 수신/DB기록 시간과 사용한 컬럼 집합을 함께 남김
    app.logger.info(
        "INGEST OK id=%s\n recv=%s\n db_created=%s\n used_cols=%s\n",
        new_id,
        server_received_at,
        db_created_at,
        ",".join(keys),
    )

    return jsonify(
        ok=True,
        id=new_id,
        server_received_at=server_received_at,
        db_created_at=db_created_at,
    )


@app.route("/api/dicom/metadata", methods=["GET"])
def list_metadata():
    """
    최근 로그 목록
    - 기본: 가벼운 목록 (raw_json 제외)
    - include_raw=1 → raw_json을 파싱하여 함께 반환
    """
    include_raw = str(request.args.get("include_raw", "")).lower() in ("1", "true", "yes")
    try:
        limit = int(request.args.get("limit", 50))
    except Exception:
        limit = 50

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        all_cols = get_column_names(conn, "dicom_metadata")

        preferred = [
            "source",
            "study_instance_uid",
            "series_instance_uid",
            "sop_instance_uid",
            "patient_id",
            "modality",
            "study_date",
            "series_description",
            "instance_number",  # 있을 수도/없을 수도
        ]
        select_cols = pick_existing(all_cols, preferred)
        if include_raw and "raw_json" in all_cols:
            select_cols.append("raw_json")

        col_sql = ", ".join(select_cols) if select_cols else "*"
        cur = conn.execute(
            f"SELECT {col_sql} FROM dicom_metadata ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        rows = [dict(r) for r in cur.fetchall()]

    if include_raw:
        for r in rows:
            if isinstance(r.get("raw_json"), str):
                try:
                    r["raw_json"] = json.loads(r["raw_json"])
                except Exception:
                    pass

    return jsonify(ok=True, items=rows, count=len(rows))


@app.route("/api/dicom/metadata/<int:item_id>", methods=["GET"])
def get_one(item_id: int):
    """
    단건 상세 (존재하는 모든 컬럼 반환; raw_json은 객체로 파싱 시도)
    """
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        all_cols = get_column_names(conn, "dicom_metadata")
        col_sql = ", ".join(all_cols) if all_cols else "*"
        cur = conn.execute(f"SELECT {col_sql} FROM dicom_metadata WHERE id=?", (item_id,))
        row = cur.fetchone()

    if not row:
        return jsonify(ok=False, error="Not found"), 404

    item = dict(row)
    if "raw_json" in item and isinstance(item["raw_json"], str):
        try:
            item["raw_json"] = json.loads(item["raw_json"])
        except Exception:
            pass

    return jsonify(ok=True, item=item)


# ========= 개발용 단독 실행 =========
if __name__ == "__main__":
    # 개발 중 단독 실행 (운영은 gunicorn 권장)
    app.run(host="127.0.0.1", port=9001, debug=True)
