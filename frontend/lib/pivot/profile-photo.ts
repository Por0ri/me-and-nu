// 프로필 사진 (2026-12-05): 올리기 전 손보기, 보여 줄 주소, 안내 문구.
// 서버가 회전 바로잡기 · 가운데 정사각형 자르기 · 256px WEBP · 사진 정보(위치 등) 지우기를 한다 (backend profile_image_service).
import { ApiError, apiBaseUrl } from "@/lib/api";

/** 사진 고르기 창의 형식. HEIC 를 빼 두면 아이폰이 JPEG 로 바꿔서 준다. */
export const PROFILE_PHOTO_ACCEPT = "image/jpeg,image/png,image/webp";
/** 서버가 받는 크기 (backend UPLOAD_MAX_BYTES 와 같다) */
export const PROFILE_PHOTO_MAX_BYTES = 5 * 1024 * 1024;
const SENDABLE = new Set(["image/jpeg", "image/png", "image/webp"]);
/** 이보다 크거나 (보통 폰 사진은 1200만~2400만 화소) 5MB 를 넘거나 HEIC 인 사진은 이만큼 (약 2300×1700) 으로 줄인
 *  JPEG 로 보낸다. 서버는 1200만 화소까지만 받고 (backend SOURCE_MAX_PIXELS), 어차피 256px 만 남긴다. */
const SHRUNK_PIXELS = 4_000_000;
/** 서버가 주는 사진 주소 모양: /api/v1/users/{회원 번호}/profile-image?v={사진 해시 앞 16자} */
const PHOTO_PATH = /^\/api\/v1\/users\/[1-9][0-9]{0,18}\/profile-image\?v=[0-9a-f]{16}$/;

export const PHOTO_PENDING = "프로필 사진 변경 기능은 준비 중이에요.";
const PHOTO_UNREADABLE = "사진을 읽지 못했어요. JPG · PNG · WEBP 사진을 골라 주세요.";
const PHOTO_TOO_LARGE = "사진이 너무 커요. 다른 사진을 골라 주세요.";
const PHOTO_FAILED = "사진을 저장하지 못했어요. 잠시 후 다시 시도해주세요.";
// 서버가 사진을 보고 거절한 이유는 서버 문구를 그대로 보여 준다.
const SERVER_PHOTO_CODES = new Set(["PROFILE_IMAGE_TOO_LARGE", "PROFILE_IMAGE_TYPE_UNSUPPORTED", "PROFILE_IMAGE_INVALID"]);

/** 얼굴 동그라미에 넣는 닉네임 첫 글자 (2026-11-25 사용자 결정: 사진이 없을 때, 채팅 · 카드 · 마이페이지 공통) */
export function nicknameInitial(nickname: string): string {
  return Array.from(nickname.trim())[0] ?? "";
}

/** 서버가 준 주소가 우리 사진 경로일 때만 API 주소를 붙여 준다. 없거나 모양이 다르면 null (첫 글자를 보여 준다). */
export function profilePhotoSrc(url: unknown): string | null {
  return typeof url === "string" && PHOTO_PATH.test(url) ? `${apiBaseUrl}${url}` : null;
}

export class ProfilePhotoError extends Error {}

export type DecodedPhoto = { source: CanvasImageSource; width: number; height: number; release(): void };
export type PhotoTools = {
  decode(file: Blob): Promise<DecodedPhoto>;
  encode(photo: DecodedPhoto, width: number, height: number): Promise<Blob | null>;
};

/** 브라우저가 한 번 읽어 가로세로를 본다. JPEG · PNG · WEBP 이고 5MB · 400만 화소 이하면 고른 파일 그대로 보내고,
 *  더 큰 사진이나 HEIC (아이폰이 안 바꿔 준 경우) 는 화소를 줄인 JPEG 로 바꾼다. 브라우저가 못 읽으면 안내만 한다. */
export async function prepareProfilePhoto(file: Blob, tools: PhotoTools = browserPhotoTools): Promise<Blob> {
  let photo: DecodedPhoto;
  try { photo = await tools.decode(file); } catch { throw new ProfilePhotoError(PHOTO_UNREADABLE); }
  try {
    const { width, height } = photo;
    if (!(width > 0 && height > 0)) throw new ProfilePhotoError(PHOTO_UNREADABLE);
    if (SENDABLE.has(file.type) && file.size <= PROFILE_PHOTO_MAX_BYTES && width * height <= SHRUNK_PIXELS) return file;
    const scale = Math.min(1, Math.sqrt(SHRUNK_PIXELS / (width * height)));
    const shrunk = await tools.encode(photo, Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale)));
    if (!shrunk || shrunk.type !== "image/jpeg") throw new ProfilePhotoError(PHOTO_UNREADABLE);
    if (shrunk.size > PROFILE_PHOTO_MAX_BYTES) throw new ProfilePhotoError(PHOTO_TOO_LARGE);
    return shrunk;
  } catch (reason) {
    throw reason instanceof ProfilePhotoError ? reason : new ProfilePhotoError(PHOTO_UNREADABLE);
  } finally {
    photo.release();
  }
}

/** 저장하거나 고르다가 난 오류를 토스트 문구로 바꾼다. */
export function profilePhotoErrorText(reason: unknown): string {
  if (reason instanceof ProfilePhotoError) return reason.message;
  if (reason instanceof ApiError) {
    if (SERVER_PHOTO_CODES.has(reason.code)) return reason.message;
    // 화면이 먼저 배포되고 서버가 아직 사진 기능 전이면 (몇 분) 준비 중으로 안내한다. 옛 서버는 사진 본문에 415 를 준다.
    if (reason.status === 404 || reason.status === 405 || reason.code === "UNSUPPORTED_MEDIA_TYPE") return PHOTO_PENDING;
    if (reason.status === 413) return PHOTO_TOO_LARGE;
  }
  return PHOTO_FAILED;
}

/** 브라우저가 사진을 읽고 (요즘 브라우저는 사진의 회전 정보를 반영한다) 캔버스로 줄여 JPEG 로 만든다. */
const browserPhotoTools: PhotoTools = {
  async decode(file) {
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.src = url;
    try {
      await image.decode();
    } catch (reason) {
      URL.revokeObjectURL(url);
      throw reason;
    }
    return { source: image, width: image.naturalWidth, height: image.naturalHeight, release: () => URL.revokeObjectURL(url) };
  },
  encode({ source }, width, height) {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) return Promise.resolve(null);
    // JPEG 는 투명을 못 담아서 투명한 곳은 흰 바탕으로 둔다.
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, width, height);
    context.drawImage(source, 0, 0, width, height);
    return new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.9));
  },
};
