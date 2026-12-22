# SmiAG — 자막 도우미

영상 페이지 링크로 한국어 자막을 미리 만들어 두고, 다음에 볼 때 재생 위치에 맞춰 보여 주는 크롬 확장 프로그램입니다.
받아쓰기와 번역은 모두 내 PC 안에서 합니다.

## 구성

| 폴더 | 하는 일 |
| --- | --- |
| `helper/` | PC 도우미. 링크에서 소리 받기(yt-dlp) → 받아쓰기(faster-whisper) → 문맥 번역(Ollama) |
| `extension/` | 크롬 확장 프로그램. 자막 만들기, 저장, 싱크 재생, .smi / .srt 내보내기 |

## 설치 (Windows, NVIDIA 6GB 기준)

1. [Python 3.12](https://www.python.org/downloads/) 설치 ("Add python.exe to PATH" 체크)
2. [Ollama](https://ollama.com/download) 설치
3. `helper/install.bat` 실행
4. `helper/start.bat` 실행 후 창을 켜 두기
5. 크롬 `chrome://extensions` → 개발자 모드 → "압축해제된 확장 프로그램을 로드합니다" → `extension` 폴더 선택

자세한 사용법과 문제 해결은 [설치와사용법.txt](설치와사용법.txt)에 있습니다.

## 가지고 있는 영상 파일

`영상파일 자막만들기.bat`에 영상 파일을 끌어다 놓으면 영상 옆에 같은 이름의 `.smi`가 생기고, 팟플레이어·곰플레이어가 자동으로 불러옵니다.

## 설정

모델 이름 등은 `helper/config.json`에서 바꿉니다. 기본 번역 모델은 Gemma 4 E4B 무검열판입니다.

## 상태

v0.5.0. 시험용 영상으로 전 과정을 확인했고, 실제 그래픽카드에서의 속도와 번역 품질은 아직 확인 전입니다.
