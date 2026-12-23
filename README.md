# Codex 모바일

Windows용 Codex에서 선택한 프로젝트의 대화를 휴대폰이나 태블릿으로 이어 가는 개인용 클라이언트입니다. 프로젝트와 세션 탐색, 새 대화, 모델과 추론 강도 선택, 사진 첨부, 추가 지시, 승인과 질문 응답, 웹 푸시를 지원합니다.

## 준비

Windows용 Codex, 사용자별 Python 3.10, .NET Framework 4의 C# 컴파일러, Tailscale이 필요합니다. PC와 모바일 기기는 같은 Tailscale 네트워크에 연결합니다. PC에서 Tailscale HTTPS 인증서 발급을 사용할 수 있어야 합니다.

아래 명령은 프로젝트 폴더에서 PowerShell로 실행합니다. 실행기는 사용자별 Python 3.10을 직접 호출하므로 같은 인터프리터에 패키지를 설치합니다.

~~~powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'
& $python -E -s -m pip install -r requirements.txt
& $python -E -s -m playwright install chromium
~~~

## 연결

1. PC에서 진행 중인 작업을 마치고 Codex를 완전히 종료합니다.
2. **Codex 모바일 실행.cmd**를 실행합니다. 이때 [DesktopBridge.cs](launcher/DesktopBridge.cs)에서 필요한 실행 파일을 빌드합니다. 일반 Codex 아이콘을 동시에 실행하지 마세요.
3. 연결 창에서 공유할 프로젝트만 추가하고 연결 코드를 발급합니다. QR 주소를 모바일에서 연 뒤 일회용 코드를 입력합니다.
4. 대화 제목 옆의 **설정**에서 프로젝트·세션·모델을 선택합니다. **전체 목록**으로 다른 대화를 찾을 수 있습니다. 홈 화면에 추가한 뒤 필요하면 알림을 켭니다.
5. 사용을 마치면 PC에서 연결을 해제하거나 모바일에서 **이 기기 해제**를 누릅니다.

인증된 기기는 작업 지시와 승인 응답을 보낼 수 있습니다. 코드 유효시간은 5분이며 연결 후에는 시간 만료가 없습니다. 한 번에 한 기기를 연결합니다. 연결 주소와 코드를 공유하지 마세요. 프로젝트 목록 제한과 명령의 실제 파일 접근 권한은 별개입니다.

## 구성과 검증

- [launcher](launcher/)에 PC 실행기와 모바일 서버, [mobile](mobile/)에 웹 화면과 [외부 라이브러리 정보](mobile/vendor/versions.json)가 있습니다.
- [verification](verification/)에는 공유 연결 검증 도구와 모의 서버가 있습니다.
- 설치된 Codex 버전에 따라 내부 연결 방식 및 로컬 기록 형식이 달라질 수 있습니다. 실행 상태와 테스트 결과는 PC에만 저장합니다.

다음 예시는 실제 계정에 지시를 보내지 않고 로컬 시험 화면에서 상단 접기 동작을 확인합니다. 출력 경로는 실행마다 새로 지정합니다.

~~~powershell
& $python -B launcher/test_fold_ui.py --output "output/fold-$(Get-Date -Format yyyyMMdd-HHmmss)"
~~~
