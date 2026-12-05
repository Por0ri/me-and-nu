"""Public V1 API, organized by first URL resource."""

from fastapi import APIRouter

from app.api.v1.admin.router import router as admin_contents_router
from app.api.v1.admin.review_router import router as admin_review_router
from app.api.v1.admin.analytics_router import router as admin_analytics_router
from app.api.v1.admin.members_router import router as admin_members_router
from app.api.v1.admin.support_router import router as admin_support_router
from app.api.v1.admin.notices_router import router as admin_notices_router
from app.api.v1.auth.router import router as auth_router
from app.api.v1.auth.oauth import router as oauth_router
from app.api.v1.chat.router import router as chat_router
from app.api.v1.contents.router import router as contents_router
from app.api.v1.inquiries.router import router as inquiries_router
from app.api.v1.me.taste import router as my_taste_router
from app.api.v1.me.topics import router as my_topics_router
from app.api.v1.onboarding.router import router as onboarding_router
from app.api.v1.policies.router import router as policies_router
from app.api.v1.reports.router import router as reports_router
from app.api.v1.subtopics.router import router as subtopics_router
from app.api.v1.topics.router import router as topics_router
from app.api.v1.users.me.activity import router as activity_router
from app.api.v1.users.me.bookmarks import router as bookmarks_router
from app.api.v1.users.me.consents import router as consents_router
from app.api.v1.users.me.my_activity import router as my_activity_router
from app.api.v1.users.me.notifications import router as notifications_router
from app.api.v1.users.me.notification_settings import router as notification_settings_router
from app.api.v1.users.me.router import router as profile_router
from app.api.v1.users.profile_image import router as profile_image_router

router = APIRouter()
router.include_router(auth_router)
router.include_router(oauth_router)
router.include_router(onboarding_router)
router.include_router(policies_router)
router.include_router(topics_router)
router.include_router(subtopics_router)
router.include_router(my_topics_router)
router.include_router(my_taste_router)
router.include_router(contents_router)
router.include_router(profile_router)
router.include_router(consents_router)
router.include_router(bookmarks_router)
router.include_router(activity_router)
router.include_router(chat_router)
router.include_router(notifications_router)
router.include_router(notification_settings_router)
router.include_router(my_activity_router)
# /users/me/... 경로들 뒤에 둔다 ({userId} 자리가 me 를 먼저 가로채지 않게).
router.include_router(profile_image_router)
router.include_router(reports_router)
router.include_router(inquiries_router)
router.include_router(admin_contents_router)
router.include_router(admin_review_router)
router.include_router(admin_analytics_router)
router.include_router(admin_members_router)
router.include_router(admin_support_router)
router.include_router(admin_notices_router)
