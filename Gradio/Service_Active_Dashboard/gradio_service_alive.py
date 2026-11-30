# -*- coding: utf-8 -*-
import datetime
import random
import gradio as gr
import pandas as pd
import logging
import os
from dotenv import load_dotenv

logging.basicConfig(format='%(asctime)s : %(levelname)s : %(message)s', level=logging.INFO)

''' pip install python-dotenv'''
load_dotenv() # will search for .env file in local folder and load variables 

TIMER_TICK=60


INITIAL_DATA = [
    {
        "서버명": "web-prod-01",
        "IP 주소": "10.0.1.10",
        "서비스명": "nginx",
        "상태": "🟢 active",
        "포트": "80, 443, 1",
        "CPU(%)": 12.4,
        "메모리(MB)": 256,
    },
    {
        "서버명": "web-prod-01",
        "IP 주소": "10.0.1.10",
        "서비스명": "docker",
        "상태": "🟢 active",
        "포트": "-",
        "CPU(%)": 5.1,
        "메모리(MB)": 512,
    },
    {
        "서버명": "web-prod-02",
        "IP 주소": "10.0.1.11",
        "서비스명": "nginx",
        "상태": "🔴 inactive",
        "포트": "80, 443",
        "CPU(%)": 0.0,
        "메모리(MB)": 0,
    },
    {
        "서버명": "was-prod-01",
        "IP 주소": "10.0.2.20",
        "서비스명": "tomcat",
        "상태": "🟢 active",
        "포트": "8080",
        "CPU(%)": 45.2,
        "메모리(MB)": 2048,
    },
    {
        "서버명": "was-prod-01",
        "IP 주소": "10.0.2.20",
        "서비스명": "redis",
        "상태": "🟢 active",
        "포트": "6379",
        "CPU(%)": 3.8,
        "메모리(MB)": 128,
    },
    {
        "서버명": "db-prod-01",
        "IP 주소": "10.0.3.30",
        "서비스명": "postgresql",
        "상태": "🟢 active",
        "포트": "5432",
        "CPU(%)": 32.0,
        "메모리(MB)": 4096,
    },
    {
        "서버명": "db-prod-01",
        "IP 주소": "10.0.3.30",
        "서비스명": "node_exporter",
        "상태": "🟡 failed",
        "포트": "9100",
        "CPU(%)": 0.0,
        "메모리(MB)": 0,
    },
    {
        "서버명": "dev-prod-01",
        "IP 주소": "10.0.3.30",
        "서비스명": "elasearch-exporter",
        "상태": "🟡 failed",
        "포트": "9100",
        "CPU(%)": 0.0,
        "메모리(MB)": 0,
    },    
]


def get_service_status(server_filter, status_filter):
  df = pd.DataFrame(INITIAL_DATA)

  # 5초마다 갱신될 때 실시간 지표처럼 보이도록 CPU 사용량 변동
  for idx, row in df.iterrows():
    if "active" in row["상태"]:
      df.at[idx, "CPU(%)"] = round(
          max(0.1, row["CPU(%)"] + random.uniform(-2.0, 2.0)), 1
      )

  # 필터링 적용
  if server_filter != "전체 (All)":
    df = df[df["서버명"] == server_filter]

  if status_filter == "Active만 보기":
    df = df[df["상태"] == "🟢 active"]
  elif status_filter == "비정상(Inactive/Failed)만 보기":
    df = df[df["상태"] != "🟢 active"]

  # 요약 지표 계산
  total_cnt = len(df)
  active_cnt = len(df[df["상태"] == "🟢 active"])
  inactive_cnt = total_cnt - active_cnt
  now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

  summary_md = f"""
    ### 📊 모니터링 요약 (자동 갱신: {TIMER_TICK}초 주기 | 최근 업데이트: {now})
    * **조회된 서비스:** 총 `{total_cnt}`개 | **정상 (Active):** `{active_cnt}`개 | **중지/오류:** `{inactive_cnt}`개
    """
  return summary_md, df


def toggle_auto_refresh(is_enabled):
  # 체크박스 상태에 따라 타이머 활성화/비활성화
  return gr.Timer(active=is_enabled)


with gr.Blocks(
    # js=js_func,
    theme=gr.themes.Soft(), title="서버별 서비스 상태 모니터링"
) as demo:
  gr.Markdown("# 🖥️ 서버별 서비스 Active 상태 대시보드")
  gr.Markdown(
      f"각 인프라 서버에서 실행 중인 주요 데몬 및 서비스의 상태를 **{TIMER_TICK}초마다"
      " 자동**으로 확인합니다."
  )

  # 5초 주기로 실행되는 타이머 객체 생성
  timer = gr.Timer(TIMER_TICK)

  with gr.Row():
    server_dropdown = gr.Dropdown(
        choices=[
            "전체 (All)",
            "web-prod-01",
            "web-prod-02",
            "was-prod-01",
            "db-prod-01",
        ],
        value="전체 (All)",
        label="서버 선택",
    )
    status_radio = gr.Radio(
        choices=["전체", "Active만 보기", "비정상(Inactive/Failed)만 보기"],
        value="전체",
        label="상태 필터",
    )
    with gr.Column():
      auto_refresh_chk = gr.Checkbox(
          value=True, label=f"⏱️ {TIMER_TICK}초 자동 새로고침 활성화"
      )
      refresh_btn = gr.Button("🔄 지금 수동 새로고침", variant="primary")

  summary_output = gr.Markdown()

  service_table = gr.Dataframe(
      headers=[
          "서버명",
          "IP 주소",
          "서비스명",
          "상태",
          "포트",
          "CPU(%)",
          "메모리(MB)",
      ],
      datatype=["str", "str", "str", "str", "str", "number", "number"],
      interactive=False,
      wrap=True,
  )

  inputs = [server_dropdown, status_radio]
  outputs = [summary_output, service_table]

  # 1. 5초 타이머 tick 이벤트 바인딩
  timer.tick(fn=get_service_status, inputs=inputs, outputs=outputs)

  # 2. 자동 새로고침 켜기/끄기 제어
  auto_refresh_chk.change(
      fn=toggle_auto_refresh, inputs=auto_refresh_chk, outputs=timer
  )

  # 3. 필터 변경, 수동 버튼 클릭, 초기 로드 시 실행
  server_dropdown.change(fn=get_service_status, inputs=inputs, outputs=outputs)
  status_radio.change(fn=get_service_status, inputs=inputs, outputs=outputs)
  refresh_btn.click(fn=get_service_status, inputs=inputs, outputs=outputs)
  demo.load(fn=get_service_status, inputs=inputs, outputs=outputs)

if __name__ == "__main__":
    ''' offline install library on window to linux'''
    ''' ldd --version on Linux'''
    ''' pip download --platform manylinux2014_x86_64  --only-binary=:all: --no-binary=:none: pillow==11.1.0 --python-version 3.9 '''
    ''' pip install ./pillow....whl --no-deps  '''
    demo.launch(server_name="0.0.0.0", server_port=7860)
    # demo.launch(auth = (os.getenv('GRADIO_USER'),os.getenv('GRADIO_PASSWORD')), server_name="0.0.0.0", server_port=7860)
