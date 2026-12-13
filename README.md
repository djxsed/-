# 역극 캐릭터 검사 봇

디스코드 포럼 게시글에서 등급을 선택해 검사하고, 질의응답방에서 세계관에 관해 질문하는 봇입니다. 한 서버에서 한 인스턴스로 운영합니다. **PC의 웹 브라우저만으로 배포할 수 있습니다.** 별도로 파이썬을 설치할 필요가 없습니다.

> **공개 전 확인** · 세계관과 등급별 기준은 비워 두었습니다. 지금도 하위·중위·상위는 기본 양식을 GPT로 검사하고 통과하면 ✅를 답니다. 정식 기준이 필요한 서버라면 [캐검 입력 파일](prompts/review.txt)을 채운 뒤 공개하세요. [질문 입력 파일](prompts/qa.txt)이 비어 있으면 `/질문`은 비용 없이 준비 중으로 응답합니다.

## 1. 사용할 디스코드 채널 준비하기

서버 관리 권한이 있는 계정으로 아래 채널을 준비합니다. 기존 채널도 그대로 쓸 수 있습니다. 이름은 안내용이며 실제로는 숫자 ID로 구분합니다.

| 용도 | 필요한 채널 | 봇에게 허용할 권한 |
| --- | --- | --- |
| 입학-신청서-캐신 | 포럼 | 채널 보기, 메시지 기록 보기, 반응 추가, 스레드에서 메시지 보내기 |
| 관리실 | 운영진 전용 텍스트 | 채널 보기, 메시지 보내기 |
| 질의응답방 | 텍스트 | 채널 보기, 메시지 보내기 |

- 포럼이 생성 목록에 보이지 않으면 서버 설정에서 커뮤니티 활성화 여부를 확인하세요.
- 일반 이용자는 포럼에 글을 쓸 수 있고, 해당 채널에서 애플리케이션 명령어 사용이 가능해야 합니다.
- 관리실은 일반 회원에게 숨기고 운영진과 봇에게만 열어 주세요. 운영진에게 포럼 글을 읽을 권한도 필요합니다.

## 2. 봇 만들고 초대하기

1. [Discord Developer Portal](https://discord.com/developers/applications)에서 **New Application**을 누르고 이름을 정합니다. 이 봇 전용 앱 하나를 만드세요.
2. 왼쪽 **Bot** 메뉴에서 **Privileged Gateway Intents → Message Content Intent**를 켜고 저장합니다. 다른 특별 인텐트는 필요 없습니다.
3. 같은 메뉴에서 **Reset Token**으로 새 토큰을 발급해 안전하게 보관합니다. 나중에 Render의 `DISCORD_TOKEN` 칸에 씁니다. Application ID, Public Key, Client Secret은 이 칸에 쓸 수 없습니다.
4. **Installation**에서 **Guild Install**을 활성화하고 Install Link에서 **Discord Provided Link**를 고릅니다. Default Install Settings의 Guild Install에 `applications.commands`와 `bot`을 추가합니다.
5. 봇 권한은 **View Channels, Read Message History, Add Reactions, Send Messages, Send Messages in Threads**를 선택하고 저장합니다. Administrator 권한은 필요 없습니다.
6. 표시된 설치 링크를 복사해 새 탭에서 열고 **서버에 추가**를 선택합니다. 봇을 초대한 후 1단계의 채널별 권한을 확인하세요. 특히 비공개 관리실은 채널 편집 → 권한에서 봇을 직접 추가합니다. 배포 전 오프라인 표시는 정상입니다.

이 봇은 디스코드 Gateway에 연결됩니다. Interactions Endpoint URL은 비워 두세요.

## 3. 서버 ID 1개와 채널 ID 3개 복사하기

디스코드 PC 앱에서 사용자 설정 → 고급 → **개발자 모드**를 켭니다. 서버 아이콘을 우클릭해 서버 ID를 복사합니다. 왼쪽 채널 목록에서 각 채널을 우클릭해 채널 ID를 복사합니다. [공식 ID 복사 안내](https://support.discord.com/hc/ko/articles/206346498)

**포럼 전체를 우클릭하세요.** 개별 신청서 글의 ID를 복사하면 그 글 안에서도 명령어가 거절됩니다. 숫자만 쓰고 링크나 `<#...>`는 넣지 않습니다.

## 4. OpenAI 키 준비하기

[API 결제 설정](https://platform.openai.com/settings/organization/billing/overview)에서 사용할 조직의 크레딧이나 결제 상태를 확인합니다. ChatGPT 구독과 API 요금은 별도입니다. [API 키 관리](https://platform.openai.com/api-keys)에서 봇 전용 프로젝트의 **Create new secret key**를 눌러 복사합니다. Render의 `OPENAI_API_KEY`로 사용합니다. [사용량](https://platform.openai.com/usage)도 확인해 주세요.

**두 비밀값은 Render 설정에만 입력하세요.** 디스코드 채팅, 공개 캡처, 프롬프트, 소스 파일, GitHub 저장소에는 적지 않습니다. 노출된 토큰은 발급처에서 무효화하고 새 값으로 Render를 갱신하세요.

## 5. GitHub에 올리기

1. 받은 ZIP을 PC에서 풀고 `bot.py`와 `render.yaml`이 보이는 폴더를 엽니다.
2. [새 저장소 만들기](https://github.com/new)에서 이름을 `academy-check-bot`으로 정하고 **Private**을 선택합니다. README 초기화 없이 **Create repository**를 누릅니다.
3. 빈 저장소의 **uploading an existing file** 또는 **Add file → Upload files**로 들어갑니다.
4. 열어 둔 폴더의 **내용물 전체**를 선택해 브라우저로 끌어 놓고 **Commit changes**를 누릅니다. ZIP 자체나 바깥 봉투 폴더는 업로드하지 않습니다.
5. 저장소 첫 화면에 `render.yaml`, `bot.py`, `rules.py`, `ai.py`, `service.py`, `requirements.txt`, `prompts/`가 바로 보여야 합니다. `prompts` 안에 두 txt 파일이 모두 있는지도 확인합니다.

## 6. 빈칸에 운영 기준 붙여 넣기

파일에서 연필 아이콘을 누르고 `[[여기에 …]]` 안내 줄을 교체한 다음 **Commit changes**를 누릅니다. 이 표시 줄은 봇이 읽을 때 제외합니다. 빈 상태로 시험해도 됩니다.

| 파일 | 작성할 내용 | 사용처 |
| --- | --- | --- |
| [prompts/review.txt](prompts/review.txt) | 캐검에 쓰는 세계관, 하위·중위·상위별 허용 범위, 금지 조건과 예외 | 자동 검사에만 사용 |
| [prompts/qa.txt](prompts/qa.txt) | 일반 이용자에게 공개할 세계관 설정, 답변 범위와 기준 | 질문에만 사용 |

두 파일은 독립적으로 읽습니다. **둘 다 알아야 할 설정은 두 곳에 넣어 주세요.** 질문용에는 공개해도 되는 정보만 적습니다. 심사 결과 형식과 응답 방식은 코드에서 처리하므로 기준과 사실 위주로 넣으면 됩니다. 양식 안내용 [character-form.txt](character-form.txt)를 포럼에 복사해 쓸 수 있습니다. 이 안내문을 고쳐도 심사 기준은 바뀌지 않습니다.

## 7. Render에 배포하기

1. [Render 대시보드](https://dashboard.render.com/)에서 **New → Blueprint**를 누릅니다. GitHub를 연결하고 해당 비공개 저장소에 접근을 허용합니다.
2. 저장소 옆 **Connect**를 누릅니다. Blueprint 이름을 정하고 올린 브랜치(보통 `main`)를 선택합니다. 기본 경로 `render.yaml`을 사용합니다.
3. **Web Service 1개, Free**로 표시되는지 확인합니다. 아래 6칸에 실제 값을 붙여 넣습니다. 따옴표와 앞뒤 공백은 빼세요.

| Render의 입력 이름 | 넣을 값 |
| --- | --- |
| `DISCORD_TOKEN` | 2단계의 디스코드 Bot 토큰 |
| `OPENAI_API_KEY` | 4단계의 API 비밀 키 |
| `GUILD_ID` | 디스코드 서버 ID |
| `FORUM_CHANNEL_ID` | 입학-신청서-캐신 포럼 전체 ID |
| `STAFF_CHANNEL_ID` | 관리실 텍스트 채널 ID |
| `QA_CHANNEL_ID` | 질의응답방 텍스트 채널 ID |

4. **Deploy Blueprint**를 누릅니다. 생성된 Web Service를 열고 **Logs**에서 `서버에 /검사, /질문 등록 완료`와 `디스코드 연결 완료`를 찾습니다. 첫 배포 시 기준 미등록 경고가 보일 수 있습니다.
5. **Live**가 되면 위쪽의 실제 `https://…onrender.com` 주소를 엽니다. `ready`가 보이면 디스코드 연결이 된 상태입니다. API 결제와 판정은 8단계로 따로 확인합니다.
6. 나중에 프롬프트를 수정하고 커밋하면 자동 배포 여부를 확인합니다. 새 배포가 시작되지 않으면 서비스의 **Manual Deploy → Deploy latest commit**을 누릅니다. 설정값 수정은 서비스의 **Environment**에서 합니다.

<details>
<summary>Blueprint를 사용하지 못할 때만 직접 설정하기</summary>

**New → Web Service**에서 같은 저장소를 연결합니다. 한 가지 경로로만 배포하세요. 두 인스턴스가 같은 토큰으로 중복 실행될 수 있습니다.

| 항목 | 값 |
| --- | --- |
| Runtime | Python 3 |
| Root Directory | 저장소 첫 화면에 파일이 보이면 비움 |
| Build Command | `python -m pip install -r requirements.txt` |
| Start Command | `python bot.py` |
| Instance Type | Free |
| Health Check Path | `/healthz` |
| Environment | 위의 6개 변수 |

`PORT`는 Render가 자동 설정합니다. 기본 모델은 `gpt-5.4-mini`입니다. 필요한 경우 `OPENAI_MODEL` 환경 변수로 바꿉니다. Responses API, 개발자 메시지, JSON Schema 구조화 출력, 프롬프트 캐시 키를 지원하는 모델을 사용하세요.
</details>

## 8. 디스코드에서 확인하기

| 순서 | 해 볼 일 | 기대 결과 |
| --- | --- | --- |
| 1 | 포럼에 테스트 글을 작성하고 그 글 안에서 `/검사` 실행 | 신청자에게만 2분간 하위·중위·상위·오리진 버튼 표시 |
| 2 | 필수 항목 하나를 비운 채 하위 선택 | 불통과 사유와 보완 안내가 본인에게만 보임. X 반응 없음 |
| 3 | 첫 메시지를 수정하고 같은 글에서 다시 `/검사` | 새 본문으로 검사. 통과 시 첫 메시지에 봇이 ✅ 하나를 추가 |
| 4 | 별도 테스트 글에서 오리진 선택 | GPT 호출 없이 관리실에 작성자와 원문 링크를 전송. 관리자가 링크로 들어가 직접 판정 |
| 5 | 질의응답방에서 `/질문` 선택 후 `내용`에 질문 입력 | 기준이 있으면 질문과 답변이 공개됨. 비어 있으면 본인에게만 준비 중 안내 |
| 6 | 10분 안에 같은 기능을 네 번째 시도 | 세 번째 처리 시점부터 10분 동안 남은 시간 표시 |

- **글 작성자와 스레드 관리 권한자**만 검사를 실행할 수 있습니다. 버튼은 명령어 실행자만 누릅니다. 검사에는 첫 메시지의 텍스트만 사용합니다. 제목, 댓글, 이미지, 첨부 파일에만 적은 정보는 읽지 않습니다.
- 순서, 마크다운, 쉼표, 가벼운 항목명 오타와 기술명 괄호는 허용합니다. 외모·특징·관계는 평가에서 제외하며 과거사는 짧아도 됩니다. 학생은 학년과 반, 교사는 담당 과목과 학년·반을 확인합니다. 최초 가입 여부는 자동 판별하지 않습니다.
- 수정 이벤트를 받으면 이전에 **봇이 단** ✅를 회수합니다. 관리자가 직접 단 체크는 건드리지 않습니다. 봇이 오프라인인 동안의 변경은 놓칠 수 있어 재검사하세요. 검사 중 본문이 바뀌면 판정을 취소합니다.
- 횟수는 사용자별로 검사 3회, 질문 3회를 따로 셉니다. 검사 버튼만 열면 차감되지 않습니다. 오리진 전달과 캐시 결과도 1회입니다. 같은 오리진 버전은 10분간 중복 전달하지 않습니다. 오류나 차단 안내는 차감하지 않습니다.
- 운영진이 오리진 통과 시 첫 글에 ✅를 직접 달고, 보완이 필요하면 작성자에게 수정 사항을 알려 주세요. 원본 글은 포럼에 계속 남아 있습니다.

## 9. 접속 상태 확인하기

**웹 주소를 주기적으로 확인하려면** [UptimeRobot](https://uptimerobot.com/)에서 **Add New Monitor → HTTP(s)**를 선택합니다. Render가 발급한 서비스 주소 끝에 `/healthz`를 붙이고 확인 간격을 5분으로 정합니다. 알림 이메일을 확인하고 **Create Monitor**를 누릅니다. 이 주소는 GPT를 호출하지 않습니다. 정상은 HTTP 200과 `ready`, 디스코드 연결이 끊겼을 때는 HTTP 503과 `offline`입니다. `/livez`는 웹 프로세스만 확인합니다.

**디스코드용 [UptimeBot](https://www.uptimebotdiscord.com/)을 쓰려면** 봇 초대 후 `/setpingchannel`로 알림 채널을 고르고 `/watchlist`에 캐검 봇 이름이나 ID를 추가하세요. 디스코드 접속 상태 알림 기능입니다. Render의 URL을 검사하는 역할은 위의 HTTP 모니터가 맡습니다.

**무료 운영 한계** · Render 무료 웹 서비스는 수신 트래픽이 15분 동안 없으면 절전될 수 있습니다. 무료 인스턴스 시간은 워크스페이스 전체에서 월 750시간을 공유하며 재시작이나 한도 초과도 가능합니다. 외부 모니터를 연결해도 24시간 무중단을 보장할 수 없습니다. 절전이 곤란하면 상시 실행되는 유료 인스턴스를 검토하세요.

## 비용과 데이터

- **동일 요청** · 한 프로세스 안에서 같은 글·본문·등급·모델·기준의 판정 또는 같은 사용자의 같은 질문 결과가 메모리에 남아 있으면 API를 호출하지 않습니다. 최대 1시간, 512건입니다. 본문을 한 글자라도 바꾸면 새 요청으로 구분합니다.
- **다른 신청서** · 인식되는 표준 양식의 항목명은 반복 전송하지 않고 값 위주로 보냅니다. 해석이 애매한 부분은 원문을 보존합니다. 고정 규칙과 출력 형식을 앞에 두고 검사·질문별 캐시 키를 사용합니다. OpenAI의 프롬프트 캐시 적중 여부는 모델, 길이, 경과 시간 등에 따라 달라지며 **같은 양식을 썼다는 이유만으로 입력 비용이 전부 면제되지는 않습니다.** Logs의 ‘캐시 입력’ 수치로 확인하세요.
- **개인정보** · 첫 글의 텍스트 또는 질문과 해당 기능의 설정이 OpenAI에 전달됩니다. 이용자에게 미리 알리고 실제 개인정보를 적지 않도록 안내하세요. 모델에는 Discord ID를 별도로 보내지 않습니다. 응답 저장은 `store=false`로 요청하지만 OpenAI의 부정 사용 모니터링 보관 정책은 별도로 적용될 수 있습니다.
- **재시작** · 결과 캐시, 횟수 제한, 중복 전달 기록은 메모리에만 보관합니다. 절전·재배포·재시작 시 초기화됩니다. 운영진이 최종 판단하고 AI 오판에 대비해 이의제기 창구를 두는 것을 권합니다.

## 막히면 여기부터 확인하기

| 증상 | 확인할 곳 |
| --- | --- |
| 저장소가 Render에 안 보임 | GitHub에서 Render 앱에 해당 비공개 저장소 접근을 허용했는지 확인 |
| `render.yaml` 또는 `requirements.txt`를 찾지 못함 | GitHub 첫 화면에 ZIP만 있거나 폴더 한 단계 아래에 파일이 있는지 확인 |
| 명령어가 안 보임 | 봇이 초대된 서버, `GUILD_ID`, `applications.commands`, 채널의 앱 명령 사용 권한 확인 후 Discord 새로고침 |
| `4014` 또는 본문이 안 보임 | Bot 메뉴의 Message Content Intent를 켜고 저장한 후 재배포. 첫 메시지에 텍스트가 있는지 확인 |
| 포럼에서 실행했는데 위치 오류가 뜸 | 포럼 전체 ID와 개별 글 ID가 바뀌지 않았는지 확인. 개별 글 안에서 명령어 실행 |
| 봇이 ✅를 달지 못함 | 포럼 채널의 메시지 기록 보기와 반응 추가 권한 확인 |
| 오리진이 전달되지 않음 | 비공개 관리실에서 봇의 채널 보기와 메시지 보내기 허용. 텍스트 채널 ID 확인 |
| OpenAI HTTP 401, 403, 404, 429 | 각각 키, 프로젝트 접근 권한, 모델 사용 가능 여부, 잔액·요청 한도를 확인 |
| `offline` 또는 응답 시간 초과 | Render의 서비스 Logs와 현재 배포 상태, Discord 연결 및 토큰 확인 |

### 개발 확인용

저장소 최상위에서 Python 3.12로 `python -m pip install -r requirements.txt` 실행 후 `python -m unittest discover -s tests -v`로 모의 테스트를 실행할 수 있습니다. 이 테스트에는 실제 토큰이나 결제가 필요 없습니다. 실제 서비스 시작 명령은 `python bot.py`입니다.

### 공식 참고 문서

[Discord 앱 설치](https://docs.discord.com/developers/quick-start/getting-started) · [포럼 글](https://docs.discord.com/developers/topics/threads) · [메시지 인텐트](https://docs.discord.com/developers/events/gateway) · [GitHub 업로드](https://docs.github.com/en/repositories/working-with-files/managing-files/adding-a-file-to-a-repository) · [Render Blueprint](https://render.com/docs/infrastructure-as-code) · [무료 플랜](https://render.com/docs/free) · [UptimeRobot 설정](https://help.uptimerobot.com/en/articles/11358364) · [OpenAI 시작](https://developers.openai.com/api/docs/quickstart) · [모델 요금](https://developers.openai.com/api/docs/models/gpt-5.4-mini) · [프롬프트 캐싱](https://developers.openai.com/api/docs/guides/prompt-caching) · [데이터 정책](https://developers.openai.com/api/docs/guides/your-data)

