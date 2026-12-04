# Asset provenance

디자인 원본의 파일·노드 식별자, 다운로드 URL, 크기와 해시를 보존하는 개발 기록입니다. 원래 `public/` 아래에 있던 17개 JSON을 같은 하위 경로로 옮겼으며 이미지·폰트 파일의 공개 경로는 그대로입니다.

셰이더의 출처·기능 기록 2개도 `lib/pivot/moving-gradient/`에서 `pivot/moving-gradient/`로 옮겼습니다. 실제 셰이더 코드와 런타임 매개변수는 기존 위치를 유지합니다.

이 디렉터리는 Next.js의 정적 파일 경로가 아닙니다. 앱 코드에서 이 기록을 import하거나 API 응답으로 전달하지 마세요. 공개 저장소에 포함된 기록까지 비밀로 만드는 조치는 아닙니다.

온보딩 화면에는 `lib/pivot/onboarding-assets.json`의 `screen`, `variable`, `file`만 전달합니다. 해당 매핑을 바꿀 때는 `pivot/bc-sources.json`의 제작 기록도 함께 갱신합니다. `tests/asset-provenance.test.cjs`가 매핑의 일치, 실제 에셋 존재와 공개 경로·런타임 모듈에서의 제작 기록 배제를 확인합니다.

검증:

```sh
node --test tests/asset-provenance.test.cjs
npm run typecheck
npm run build -- --webpack
```

운영 반영에는 새 빌드의 배포가 필요합니다. 이미 내려받았거나 과거 배포에 남은 파일을 회수하는 조치는 아닙니다.
