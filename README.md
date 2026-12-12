# 폰 자동화

Windows PC 한 대가 같은 Wi-Fi의 안드로이드 폰에서, 정해 둔 시각에 반복 작업을 대신 합니다.

## 초기 설치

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

**3. 설정**

- 백업 파일이 있으면: `restore.bat`을 실행하고 zip을 고릅니다. 5번으로 넘어갑니다.
- 처음이면: 4번을 진행합니다.

**4. 디스코드 봇과 설정 파일** (처음일 때만)

1. 비공개 서버에 `#결과`, `#알림` 채널을 만듭니다.
2. [개발자 포털](https://discord.com/developers/applications)에서 봇을 만들고 토큰을 복사합니다.
3. **Message Content Intent**를 켜고 서버에 초대합니다. 권한과 ID 복사 방법은 [매뉴얼 1.3](MANUAL.md#13-디스코드-봇)에 있습니다.
4. `config.example.toml`을 `config.toml`로 복사하고 네 값을 채웁니다.

```toml
[discord]
token = "봇 토큰"
user_id = 0             # 내 디스코드 사용자 ID
result_channel_id = 0   # #결과
alert_channel_id = 0    # #알림
```

**5. 시작**: `start.bat`을 더블클릭합니다. `#결과`에 "러너를 시작했습니다"가 오면 됩니다.

## 백업과 복원

| 하려는 일 | 방법 |
|---|---|
| 백업 | `backup.bat` 실행. `backups` 폴더에 zip이 생깁니다. 러너가 떠 있어도 됩니다 |
| 복원 | 러너 창을 닫고 `restore.bat` 실행. 뜨는 창에서 zip을 고릅니다 |

- **담기는 것**: `config.toml`, `devices.toml`, 지침서, 실행 기록, 이 PC의 ADB 키.
- **빠지는 것**: 실행별 화면 기록(`data/runs`)과 로그. 크고, 없어도 동작합니다.
- **다른 PC에서 복원해도** ADB 키가 함께 옮겨져서 폰을 다시 페어링하지 않아도 됩니다.
- **복원 전에** 지금 상태를 `backups/before-restore-….zip`으로 먼저 남깁니다.
- zip에는 봇 토큰과 ADB 키가 들어 있습니다. 남에게 주지 마세요.

## 무엇인가

- **할 일**은 한국어로 쓴 지침서 파일에 적습니다. 코드를 고치지 않습니다.
- **화면 조작**은 Claude Code가 화면을 보고 판단합니다. 앱이 바뀌어도 지침서만 고치면 됩니다.
- **결과와 승인 요청**은 디스코드로 받습니다.

```
지침서(.md) ─▶ 러너(PC) ─▶ Claude Code ─▶ 무선 ADB ─▶ 폰
                  │
                  └─▶ 디스코드: 결과 · 알림 · 승인 버튼 · 명령
```

| 항목 | 조건 |
|---|---|
| PC | Windows 10/11, 항상 켜 둠 |
| 폰 | Android 11 이상, PC와 같은 Wi-Fi |
| Claude | Pro 또는 Max 요금제 (API 키는 쓰지 않음) |
| 디스코드 | 본인만 있는 서버와 봇 하나 |

## 쓰기

**1. 폰 등록**

1. 폰: 개발자 옵션 → 무선 디버깅 켜기 → "페어링 코드로 기기 페어링"
2. 디스코드: `/pair`에 이름, 페어링 주소, 코드, 연결 주소를 넣습니다.

**2. 지침서 넣기**: `guides` 폴더에 `.md` 파일을 만듭니다.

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

**3. 시험**: 디스코드에서 `/run 작업:버전확인`

## 명령

| 명령 | 동작 |
|---|---|
| `/run 작업 [기기]` | 지금 실행 |
| `/stop 작업 기기` | 실행 중인 건 중단 |
| `/skip 작업 [기기]` | 오늘 남은 예정 건너뛰기 |
| `/enable 작업` · `/disable 작업` | 자동 실행 켜기 · 끄기 |
| `/status` | 지금 현황 |
| `/pair …` | 기기 등록 · 다시 페어링 |

## 대화로 조작

집 밖에서 Claude 앱으로 대화하면서 폰을 조작할 수 있습니다. 설정은 [ai-android-remote-chat](https://github.com/han-um/ai-android-remote-chat)을 따릅니다.
이쪽에서 할 일은 하나입니다: `connect-chat.bat`을 실행하고 대화 폴더를 고릅니다.

예약 작업이 쓰는 중인 기기는 대화에서 조작되지 않고, 대화가 쓰는 중인 기기의 예약 작업은 기다립니다.

## 문제가 생기면

`check.bat`을 실행합니다. 무엇이 잘못됐고 다음에 무엇을 할지 알려 줍니다.

## 폴더

| 폴더 | 내용 |
|---|---|
| `app/` | 러너: 예약, 지침서, 기록, 디스코드 봇 |
| `phone/` | 폰 조작: ADB 연결, 화면 읽기, 폰 도구 서버, 기기 잠금. 러너와 대화가 함께 씀 |

## 문서

- [상세 매뉴얼](MANUAL.md): 모든 설정과 사용법, 문제 해결
- [개발 히스토리](HISTORY.md): 왜 이렇게 만들었는지

## 라이선스

[MIT](LICENSE)
