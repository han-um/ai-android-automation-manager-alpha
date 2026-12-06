# 폰 자동화

Windows PC 한 대가 같은 Wi-Fi의 안드로이드 폰에서, 정해 둔 시각에 반복 작업을 대신 합니다.

- **할 일**은 한국어로 쓴 지침서 파일에 적습니다. 코드를 고치지 않습니다.
- **화면 조작**은 Claude Code가 화면을 보고 판단합니다. 앱이 바뀌어도 지침서만 고치면 됩니다.
- **결과와 승인 요청**은 디스코드로 받습니다.

```
지침서(.md) ─▶ 러너(PC) ─▶ Claude Code ─▶ 무선 ADB ─▶ 폰
                  │
                  └─▶ 디스코드: 결과 · 알림 · 승인 버튼 · 명령
```

## 필요한 것

| 항목 | 조건 |
|---|---|
| PC | Windows 10/11, 항상 켜 둠 |
| 폰 | Android 11 이상, PC와 같은 Wi-Fi |
| Claude | Pro 또는 Max 요금제 (API 키는 쓰지 않음) |
| 디스코드 | 본인만 있는 서버와 봇 하나 |

## 설치

**1. 프로그램 설치** (PowerShell, 끝나면 창을 새로 엽니다)

```
winget install -e --id Python.Python.3.13
winget install -e --id Google.PlatformTools
winget install -e --id Anthropic.ClaudeCode
```

**2. 프로젝트 준비** (이 폴더에서)

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
claude auth login
```

**3. 디스코드 봇**

1. 비공개 서버에 `#결과`, `#알림` 채널을 만듭니다.
2. [개발자 포털](https://discord.com/developers/applications)에서 봇을 만들고 토큰을 복사합니다.
3. **Message Content Intent**를 켜고 서버에 초대합니다.

권한과 ID 복사 방법은 [매뉴얼 1.3](MANUAL.md#13-디스코드-봇)에 있습니다.

**4. 설정 파일**

`config.example.toml`을 `config.toml`로 복사하고 네 값을 채웁니다.

```toml
[discord]
token = "봇 토큰"
user_id = 0             # 내 디스코드 사용자 ID
result_channel_id = 0   # #결과
alert_channel_id = 0    # #알림
```

## 쓰기

**1. 시작**: `start.bat`을 더블클릭합니다. `#결과`에 "러너를 시작했습니다"가 오면 됩니다.

**2. 폰 등록**

1. 폰: 개발자 옵션 → 무선 디버깅 켜기 → "페어링 코드로 기기 페어링"
2. 디스코드: `/pair`에 이름, 페어링 주소, 코드, 연결 주소를 넣습니다.

**3. 지침서 넣기**: `guides` 폴더에 `.md` 파일을 만듭니다.

```markdown
---
name: 버전확인
schedule: "7 9 * * *"     # 매일 09:07
devices: [s23]
---

## 목표
설정 앱에서 안드로이드 버전을 찾아 보고한다.

## 성공 기준
버전 숫자가 화면에 보이고, 그 값을 결과 요약에 적었다.

## 하면 안 되는 것
설정을 바꾸지 않는다.
```

저장하면 바로 반영됩니다. 재시작은 필요 없습니다.

**4. 시험**: 디스코드에서 `/run 작업:버전확인`

## 명령

| 명령 | 동작 |
|---|---|
| `/run 작업 [기기]` | 지금 실행 |
| `/stop 작업 기기` | 실행 중인 건 중단 |
| `/skip 작업 [기기]` | 오늘 남은 예정 건너뛰기 |
| `/enable 작업` · `/disable 작업` | 자동 실행 켜기 · 끄기 |
| `/status` | 지금 현황 |
| `/pair …` | 기기 등록 · 다시 페어링 |

## 문제가 생기면

`check.bat`을 실행합니다. 무엇이 잘못됐고 다음에 무엇을 할지 알려 줍니다.

## 문서

- [상세 매뉴얼](MANUAL.md): 모든 설정과 사용법, 문제 해결
- [개발 히스토리](HISTORY.md): 왜 이렇게 만들었는지

## 라이선스

[MIT](LICENSE)
