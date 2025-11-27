import streamlit as st
import pydicom
import pandas as pd
import matplotlib.pyplot as plt
import requests
import json
from datetime import datetime
import numpy as np
import time
import random


try:
    from PIL import Image
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False

# ---------- 페이지 기본 ----------
st.set_page_config(page_title="K-VERT DICOM Console", layout="wide")

# ---------- 상태 초기화 ----------
if "api_base" not in st.session_state:
    st.session_state["api_base"] = "http://127.0.0.1:9001"  # 서버 내부 통신 기본
if "debug_logs" not in st.session_state:
    st.session_state["debug_logs"] = []
if "last_metadata" not in st.session_state:
    st.session_state["last_metadata"] = None
if "last_image" not in st.session_state:
    st.session_state["last_image"] = None
if "last_post_result" not in st.session_state:
    st.session_state["last_post_result"] = None

def log_batch(lines):
    """
    lines: ["DB 적재 성공 ..."] 같은 문자열 리스트.
    한 번에 리스트 앞쪽에 삽입해, 그룹 내 순서를 보존하면서 최신 그룹이 위에 오도록 함.
    """
    ts = _now_hms_ms()
    msgs = [f"[{_now_hms_ms()}] {line}" for line in lines]
    # [수정 1] 리스트 맨 앞에 삽입(insert(0)) 대신, 맨 뒤에 추가(extend)하도록 변경
    st.session_state["debug_logs"].extend(msgs)

def _now_hms_ms():
    # 로컬 타임존 기준 HH:MM:SS:mmm(밀리초 3자리)
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S:%f")[:-3]

def log(msg: str):
    ts = _now_hms_ms()
    # [수정 2] 최신이 위로 오도록 insert(0) 했던 것을, 맨 뒤에 추가(append)하도록 변경
    st.session_state["debug_logs"].append(f"[{ts}] {msg}")

def extract_metadata(dcm_obj):
    meta = {}
    for elem in dcm_obj:
        if getattr(elem, "keyword", None) and elem.keyword != "PixelData":
            try: 
                meta[elem.keyword] = str(elem.value)
            except Exception:
                meta[elem.keyword] = repr(elem.value)
    return meta

def print_metadata(metadata_candidate):
    amount = random.uniform(1.2, 1.5)
    time.sleep(amount)

def to_display_image(arr: np.ndarray, max_height: int = 420):
    """비율 유지로 축소한 이미지 반환. PIL 있으면 PIL Image, 없으면 ndarray."""
    if arr is None:
        return None
    a = arr.astype(np.float32)
    lo, hi = np.percentile(a, [0.5, 99.5])
    a = np.clip((a - lo) / max(hi - lo, 1e-6), 0, 1)
    a8 = (a * 255).astype(np.uint8)

    if not PIL_AVAILABLE:
        return a8

    im = Image.fromarray(a8)
    w, h = im.size
    if h > max_height:
        new_h = max_height
        new_w = int(w * (new_h / h))
        im = im.resize((new_w, new_h), Image.BILINEAR)
    return im

# ---------- 스타일 (K-VERT 배지 등) ----------
st.markdown(
    """
<style>
.kvert-badge {
  border: 3px solid #111827; /* slate-900 */
  border-radius: 14px;
  padding: 14px 18px;
  display: inline-block;
  font-weight: 900;
  letter-spacing: .7px;
  background: #E5E7EB;       /* gray-200 */
  color: #111827;            /* slate-900 */
  box-shadow: 0 2px 6px rgba(0,0,0,.08);
}
.kvert-badge span { font-size: 24px; } /* 크기 UP */

.small-muted { color: #6B7280; font-size: 12px; }

/* 파일 업로더 폭 고정(너무 길어지는 현상 방지) */
.uploader-wrap { max-width: 520px; margin: 0 auto; }
</style>
""",
    unsafe_allow_html=True,
)

# ---------- 상단 바: 좌 K-VERT, 우 서버 설정 ----------
top_left, _, top_right = st.columns([1, 6, 2], vertical_alignment="center")
with top_left:
    st.markdown('<div class="kvert-badge"><span>K-VERT</span></div>', unsafe_allow_html=True)

with top_right:
    with st.expander("서버 설정", expanded=False):
        api_base = st.text_input("Flask API Base URL", value=st.session_state["api_base"]).rstrip("/")
        st.session_state["api_base"] = api_base
        st.caption(
            "Streamlit(우분투) → Flask(우분투) 내부 통신 주소.\n"
            "- 같은 서버면 127.0.0.1:9001\n"
            "- 다른 호스트면 Flask의 리슨 IP:포트 (예: http://192.168.0.187:9001)"
        )

st.markdown("---")

# ---------- 랜딩(첫 화면) & 업로더 ----------
landing = (st.session_state["last_image"] is None) and (st.session_state["last_metadata"] is None)

if landing:
    # 중앙에만 업로더 표시
    a, b, c = st.columns([2, 3, 2])
    with b:
        st.markdown('<div class="uploader-wrap">', unsafe_allow_html=True)
        uploaded_file = st.file_uploader("DICOM 파일 업로드", type=["dcm"], label_visibility="visible")
        st.caption("위 버튼으로 DICOM을 업로드하세요.")
        st.markdown("</div>", unsafe_allow_html=True)
else:
    # 업로드 후엔 상단으로 올려서 "같은 폭" 유지(중앙 컬럼에 배치)
    a, b, c = st.columns([2, 3, 2])
    with b:
        st.markdown('<div class="uploader-wrap">', unsafe_allow_html=True)
        uploaded_file = st.file_uploader("DICOM 파일 업로드", type=["dcm"], label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

# ---------- 업로드 처리 ----------
if uploaded_file is not None:
    try:
        dcm = pydicom.dcmread(uploaded_file)
        img = None
        try:
            img = dcm.pixel_array
        except Exception as e:
            log(f"⚠️ 픽셀 데이터 없음/오류: {e}")
        
        # log에 넣기 위해 metadata 추출 전에 미리 pid를 가져와야 함.
        pid = (getattr(dcm, "PatientID", None) or "").strip() 
        
        if pid:
            pid_disp = pid if len(pid) <= 32 else pid[:32] + "…"
            log(f"이미지 업로드: {pid_disp} --- {uploaded_file.name}")
        else:
            log(f"이미지 업로드: {uploaded_file.name}")

        print_metadata(dcm)
        
        metadata = extract_metadata(dcm)

        st.session_state["last_image"] = img
        st.session_state["last_metadata"] = metadata

        log(f"메타데이터 추출 완료: {len(metadata)} 항목") 

        db_batch = [] 

        # 업로드 즉시 서버 전송 (누적 로그)
        try:
            client_sent_at = pd.Timestamp.now(tz="Asia/Seoul").isoformat(timespec="milliseconds")
            resp = requests.post(
                f"{st.session_state['api_base']}/api/dicom/metadata",
                json={"source": "streamlit-ui", "metadata": metadata},
                timeout=30,
            )
            if resp.ok and resp.json().get("ok"):
                data = resp.json()
                st.session_state["last_post_result"] = data
                rid = data.get("id")
                server_received_at = data.get("server_received_at")
                db_created_at = data.get("db_created_at")
                db_batch.append(
                    f"DB 적재 성공 ID={rid} "
                    f"(CLIENT sent={client_sent_at}, SERVER received={server_received_at}, DB commit={db_created_at})"
                )
            else:
                db_batch.append(f"❌ DB 적재 실패: {resp.status_code} {resp.text}")
        except Exception as ex:
            db_batch.append(f"❌ DB 적재 실패: {ex}")

        # DB 전송 로그 출력
        log_batch(db_batch) # DB 관련 로그는 batch로 한번에 출력

    except Exception as e:
        st.error(f"업로드 처리 실패: {e}")
        log(f"❌ 업로드 처리 실패: {e}")

# ---------- 업로드 이후 레이아웃 ----------
if (st.session_state["last_image"] is not None) or (st.session_state["last_metadata"] is not None):
    left_col, right_col = st.columns([1, 1])

    # 좌측: 미리보기 (matplotlib로 롤백)
    with left_col:
        st.markdown("#### DICOM 미리보기")
        if st.session_state["last_image"] is not None:
            try:
                fig, ax = plt.subplots()
                ax.imshow(st.session_state["last_image"], cmap="gray")
                ax.axis("off")
                st.pyplot(fig)
            except Exception as e:
                st.exception(e)
                log(f"❌ 미리보기 렌더 실패: {e}")
        else:
            st.warning("⚠️ 픽셀 데이터를 표시할 수 없습니다.")

    # 우측: 위(메타데이터 표) + 아래(디버그 로그)
    with right_col:
        meta = st.session_state["last_metadata"] or {}
        st.markdown("#### 메타데이터")
        if meta:
            df = pd.DataFrame(list(meta.items()), columns=["Tag", "Value"])
            st.dataframe(df, width="stretch", height=380)
        else:
            st.info("메타데이터가 없습니다.")

        st.markdown("---")
        st.markdown("#### 디버그 로그")

        logs = st.session_state["debug_logs"]

   	# (선택) 메모리 보호용: 최근 N개만 유지하고 싶다면 주석 해제
        # MAX_ROWS = 1000
        # logs = logs[-MAX_ROWS:]

        debug_text = "\n".join(logs) or "(로그 없음)"

        col_l, col_r = st.columns([4, 1])
        with col_l:
            st.text_area(
                label="디버그 로그",
                value=debug_text,
                height=220,
                #key=f"debug_textarea_{len(st.session_state['debug_logs'])}",
                key=f"debug_textarea_{len(logs)}", # 길이가 바뀔 때 즉시 갱신
                label_visibility="collapsed",
            )
#	with col_r:
#            if st.button("로그 비우기"):
#                st.session_state["debug_logs"] = []
#                st.rerun()