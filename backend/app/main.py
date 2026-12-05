from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import router as v1_router
from app.api.v1.debates.router import router as debate_router
from app.api.dev.auth import router as dev_auth_router
from app.api.health import router as health_router
from app.core.config import settings
from app.core.exceptions import install_exception_handlers
from app.core.oauth_logging import install_oauth_access_log_filter
from app.core.redis import redis_lifespan
from app.services.profile_image_service import UPLOAD_PATH as PROFILE_IMAGE_UPLOAD_PATH
from app.services.profile_image_service import VIEW_PATH as PROFILE_IMAGE_VIEW_PATH


def _sends_raw_image(request: Request) -> bool:
    """프로필 사진 올리기만 본문이 JSON 이 아니라 사진 파일 그대로다 (2026-12-05)."""
    return request.method == "PUT" and request.url.path == PROFILE_IMAGE_UPLOAD_PATH


def _keeps_image_cache(request: Request, response) -> bool:
    """프로필 사진 보기는 브라우저가 저장해 둬야 해서 라우트가 정한 Cache-Control 을 둔다 (오류는 그대로 no-store)."""
    return (
        request.method == "GET"
        and PROFILE_IMAGE_VIEW_PATH.match(request.url.path) is not None
        and response.status_code in (200, 304)
        and "cache-control" in response.headers
    )


def create_app(enable_dev_api: bool | None = None, enable_debate: bool | None = None) -> FastAPI:
    install_oauth_access_log_filter()
    dev_api_enabled = settings.enable_dev_api if enable_dev_api is None else enable_dev_api
    # 토론방은 기능 스위치가 켜진 서버에서만 등록한다 (켜기 전에 그 환경 DB에 토론 migration을 먼저 적용).
    debate_enabled = settings.debate_enabled if enable_debate is None else enable_debate
    description = "현재 구현된 공개 API를 V1.1 계약에 맞춘 로컬 범위입니다. 미구현 V1.1 API는 등록되지 않습니다."
    if dev_api_enabled and settings.enable_dev_auth_bypass:
        description += " 로컬 Swagger 테스트 모드: 로그인과 CSRF 입력 없이 전용 데모 사용자로 보호 API를 호출할 수 있습니다."
    else:
        description += " /auth/session의 csrfToken을 Swagger Authorize에 입력하세요. 소셜 로그인은 공급자 설정 후 /auth/login/{provider}에서 시작하며, 활성화된 개발용 로그인도 사용할 수 있습니다."
    api = FastAPI(
        title="큐레이팅 플랫폼 REST API",
        version="1.1.0-local",
        description=description,
        lifespan=redis_lifespan,
    )
    @api.middleware("http")
    async def v1_response_contract(request: Request, call_next):
        path = request.url.path
        if (path.startswith("/api/v1/") and request.method in {"POST", "PUT", "PATCH"}
                and not _sends_raw_image(request)):
            has_body = request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if has_body and content_type and content_type != "application/json" and not content_type.endswith("+json"):
                return JSONResponse(
                    status_code=415,
                    content={"code": "UNSUPPORTED_MEDIA_TYPE", "message": "JSON Content-Type을 사용해 주세요."},
                    headers={"Cache-Control": "private, no-store"},
                )
        response = await call_next(request)
        if path.startswith("/api/v1/") and not _keeps_image_cache(request, response):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    api.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    api.include_router(health_router)
    api.include_router(v1_router, prefix="/api/v1")
    if debate_enabled:
        api.include_router(debate_router, prefix="/api/v1")
    if dev_api_enabled:
        api.include_router(dev_auth_router, prefix="/api/v1/dev")
    install_exception_handlers(api)
    return api


app = create_app()
