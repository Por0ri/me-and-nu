"use client";

import { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { orderedHomeSlides, type HomeCardModel, type HomeDetailHandler, type HomeSlideModel, type HomeState, type HomeWorkSuggestion } from "@/lib/pivot/home";
import type { RecentSearch } from "@/lib/pivot/recent-search";
import { dismissActionNotice, isTimedNotice, noticeKey } from "@/lib/pivot/action-notice";
import { bookmarkPending, bookmarkValue, type BookmarkControls } from "@/lib/pivot/bookmark-service";
import { ContentCarousel } from "./content-carousel";
import { HomeEntryImage } from "./home-entry-image";
import { WindowedHomeFeed } from "./windowed-home-feed";
import { scrollHomeTo } from "./home-scroll";
import styles from "./home.module.css";
import { HomeAIButton } from "./home-ai-button";
import { HomeAIChat } from "./home-ai-chat";
import chatStyles from "./chat.module.css";
import { useHomeExposure, useInteractions } from "./interaction-context";
import { PullToRefresh } from "./pull-to-refresh";
import { LEAVE_HOME_FOR_TALK } from "@/lib/pivot/home-feed-memory";

type HomeNotice = { message: string; postId?: string };

/** Whether an unread notification arrived today; every screen's header bell shows the same dot. */
export const NewNoticeContext = createContext(false);

/** 다른 pivot 페이지로 옮겨 가기 (TALK → /pivot/debate). app/pivot/layout.tsx 의 PivotNavigateProvider 가 채운다.
 *  이 파일은 next/navigation 을 불러오지 않는다 (테스트가 이 파일을 그대로 읽는다). 없으면 브라우저가 새로 연다. */
export const PivotNavigateContext = createContext<((path: string) => void) | null>(null);

export function HomeHeader({ title = "홈", showMascot = true, showNotification = true, showTitle = false, onNotice, onBack, onNotifications }: {
  title?: string; showMascot?: boolean; showNotification?: boolean; onNotice?: (message: string) => void; onNotifications?: () => void;
  /** A round back button before the logo (My Page sub-pages such as 프로필 수정, 2026-11 design). */
  onBack?: () => void;
  /** The screen name in place of the logo, so a page entered from another reads as its end (2026-12 연주님 '추가 수정사항': 프로필 수정). */
  showTitle?: boolean;
} = {}) {
  const [notice, setNotice] = useState("");
  const hasNewNotice = useContext(NewNoticeContext);
  const back = onBack ? <button type="button" className={styles.headerBack} aria-label="뒤로가기" onClick={onBack}>
    <span><img src="/pivot/detail/back.svg" alt="" width={24} height={24} /></span>
  </button> : null;
  return <header className={styles.header} data-home-header="">
    {showTitle ? <div className={`${styles.brand} ${styles.titled}`}>{back}<h1 className={styles.headerTitle} tabIndex={-1}>{title}</h1></div> : <>
      <p className={styles.brand}>
        {back}
        <img src="/pivot/home/chrome/logo.svg" alt="me;nu" width={103} height={20.5862} />
        <span>Little discoveries<br />for a more you</span>
      </p>
      <h1 className={styles.srOnly} tabIndex={-1}>{title}</h1>
    </>}
    {showMascot ? <div className={styles.headerMascot} aria-hidden="true"><img src="/pivot/home/chrome/mascot.png" alt="" /></div> : null}
    {showNotification ? <button type="button" className={styles.notification} aria-label="알림" aria-description={hasNewNotice ? "오늘 온 새 알림이 있어요" : undefined} aria-disabled={!onNotifications || undefined} data-notification-navigation=""
      onClick={onNotifications ?? (() => (onNotice ?? setNotice)("알림 기능은 준비 중이에요."))}><img src="/pivot/home/chrome/notification.svg" alt="" width={24} height={24} />{hasNewNotice ? <span className={styles.notificationDot} aria-hidden="true" data-new-notice="" /> : null}</button> : null}
    {notice ? <p className={styles.pendingNotice} role="status">{notice}</p> : null}
  </header>;
}

/** 화면 아래에 꽉 찬 하단바 HOME · SAVE · TALK · MY (2026-11-23 시안). 지금 화면의 메뉴는 연보라 알약.
 *  AI 마스코트는 하단바 바로 위 오른쪽에 따로 떠 있어서(chatStyles.dockLayer), 펼쳐도 하단바를 가리지 않고 메뉴도 그대로 눌린다. */
export function HomeNavigation({ onHome, onSaved, onTalk, onMy, active = "home", hideAI = false, onNotice, chat = false, onViewDetail }: {
  onHome?: () => void; onSaved?: () => void; onMy?: () => void;
  /** TALK 을 눌렀을 때. 없으면 토론방(/pivot/debate)으로 옮겨 간다. */
  onTalk?: () => void;
  active?: "home" | "saved" | "talk" | "my"; hideAI?: boolean;
  onNotice?: (message: string) => void;
  /** 서비스 홈: AI 버튼이 대화를 연다. 시연 화면은 기존 준비 중 안내를 그대로 둔다. */
  chat?: boolean;
  /** AI 대화 속 글 카드를 누르면 여는 상세 */
  onViewDetail?: HomeDetailHandler;
} = {}) {
  const navigate = useContext(PivotNavigateContext);
  const [aiExpanded, setAiExpanded] = useState(false);
  const [localNotice, setLocalNotice] = useState({ message: "" });
  const notice = localNotice.message;
  function setNotice(message: string) { setLocalNotice({ message }); }
  useEffect(() => {
    if (onNotice) return;
    return dismissActionNotice(localNotice.message, () => {
      setLocalNotice(current => current === localNotice ? { message: "" } : current);
    });
  }, [localNotice, onNotice]);
  function openTalk() {
    if (onTalk) { onTalk(); return; }
    if (active === "talk") return;
    // 홈에 TALK 으로 간다고 알려 지금 피드 · 자리를 기억해 두게 한다 (돌아오면 이어서 본다, home-feed-memory.ts)
    window.dispatchEvent(new Event(LEAVE_HOME_FOR_TALK));
    if (navigate) navigate("/pivot/debate"); else window.location.assign("/pivot/debate");
  }
  return <>
    <div className={styles.bottomBar} data-bottom-bar="">
      <nav aria-label="주요 메뉴" className={styles.navigation}>
        <button type="button" aria-current={active === "home" ? "page" : undefined} onClick={() => { if (onHome) { onHome(); return; } scrollHomeTo(0); document.querySelector<HTMLHeadingElement>("main h1")?.focus({ preventScroll: true }); }}><span>HOME</span></button>
        <button type="button" data-saved-navigation="" aria-current={active === "saved" ? "page" : undefined}
          aria-disabled={!onSaved && active !== "saved" || undefined} onClick={() => { if (active === "saved") { onSaved?.(); return; } if (onSaved) onSaved(); else (onNotice ?? setNotice)("SAVE 화면은 준비 중이에요. 저장은 수행하지 않아요."); }}><span>SAVE</span></button>
        <button type="button" data-talk-navigation="" aria-current={active === "talk" ? "page" : undefined} onClick={openTalk}><span>TALK</span></button>
        <button type="button" data-my-navigation="" aria-current={active === "my" ? "page" : undefined}
          aria-disabled={!onMy && active !== "my" || undefined} onClick={() => { if (active === "my") { onMy?.(); return; } if (onMy) onMy(); else (onNotice ?? setNotice)("MY 화면은 준비 중이에요."); }}><span>MY</span></button>
      </nav>
    </div>
    {hideAI ? null : <div className={chatStyles.dockLayer}>
      {chat ? <HomeAIChat expanded={aiExpanded} onExpandedChange={setAiExpanded} onViewDetail={onViewDetail} />
        : <HomeAIButton onNotice={onNotice ?? setNotice} />}
    </div>}
    {notice ? <p key={noticeKey(localNotice)} className={styles.pendingNotice} role="status" data-timed={isTimedNotice(notice) || undefined}>{notice}</p> : null}
  </>;
}

export type SearchNotice = { message: string; id: number };

/** Home search (service only). open: typing, with the back button, the panel and the dimmed screen.
 *  result: the cards found by the last search, shown alone instead of the feed ("no result" when empty). */
export type HomeSearchView = {
  open: boolean;
  result: { label: string; cards: readonly HomeCardModel[] } | null;
  suggestions: readonly HomeWorkSuggestion[];
  recent: readonly RecentSearch[];
  onOpen(): void;
  onBack(): void;
  onClear(): void;
  onClose(): void;
  onPick(entry: RecentSearch): void;
  onRemoveRecent(entry: RecentSearch): void;
  onClearRecent(): void;
};

function CloseIcon({ size = 20 }: { size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path d="M6.4 19 5 17.6l5.6-5.6L5 6.4 6.4 5l5.6 5.6L17.6 5 19 6.4 13.4 12l5.6 5.6-1.4 1.4-5.6-5.6Z" fill="currentColor" />
  </svg>;
}

// Under the box: recent searches while it is empty, up to three matching works while typing.
function SearchPanel({ id, query, search }: { id: string; query: string; search: HomeSearchView }) {
  if (query.trim()) {
    return search.suggestions.length ? <div id={id} className={styles.searchPanel}>
      <ul aria-label="관련 작품">{search.suggestions.map((work) => <li key={work.id}>
        <button type="button" className={styles.searchPick} onClick={() => search.onPick({ label: work.name, workId: work.id })}>{work.name}</button>
      </li>)}</ul>
    </div> : null;
  }
  return search.recent.length ? <div id={id} className={styles.searchPanel}>
    <div className={styles.recentHeader}>
      <h2>최근 검색</h2>
      <button type="button" onClick={search.onClearRecent}>모두 삭제</button>
    </div>
    <ul aria-label="최근 검색">{search.recent.map((entry) => <li key={`${entry.workId ?? ""}:${entry.label}`} className={styles.recentItem}>
      <button type="button" className={styles.searchPick} onClick={() => search.onPick(entry)}>{entry.label}</button>
      <button type="button" className={styles.recentRemove} aria-label={`최근 검색 ${entry.label} 삭제`} onClick={() => search.onRemoveRecent(entry)}><CloseIcon size={24} /></button>
    </li>)}</ul>
  </div> : null;
}

export function WorkSearchField({ value, onChange, onSubmit, notice, onNoticeEnd, search, active = false }: {
  value: string; onChange: (value: string) => void; onSubmit?: (value: string) => void;
  notice?: SearchNotice | null; onNoticeEnd?: () => void;
  search?: HomeSearchView; active?: boolean;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  return <div role="search" aria-label="작품 검색" className={styles.search} data-search-active={active || undefined}>
    <label htmlFor={id} className={styles.srOnly}>작품 이름</label>
    <div className={styles.searchRow}>
      {search && active ? <button type="button" className={styles.searchBack} aria-label="검색 나가기" onClick={search.onBack}>
        <img src="/pivot/detail/back.svg" alt="" width={24} height={24} />
      </button> : null}
      <div className={styles.searchInput}>
        <img src="/pivot/home/chrome/search.svg" alt="" width={16} height={16} />
        <input ref={input} id={id} type="search" value={value} onChange={(event) => onChange(event.target.value)}
          onFocus={search?.onOpen}
          onKeyDown={(event) => {
            if (search && event.key === "Escape") { event.preventDefault(); search.onBack(); input.current?.blur(); return; }
            // Korean input: Enter that finishes a composing syllable is not a search.
            if (onSubmit && event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); onSubmit(value); if (search) input.current?.blur(); }
          }}
          enterKeyHint={onSubmit ? "search" : undefined} aria-expanded={search ? search.open : undefined}
          aria-controls={search?.open ? `${id}-panel` : undefined}
          placeholder="작품 이름으로 검색해보세요" aria-describedby={`${id}-help`} autoComplete="off" />
        {search && value ? <button type="button" className={styles.searchClear} aria-label="검색어 지우기"
          onClick={() => { search.onClear(); input.current?.focus(); }}><CloseIcon size={22} /></button> : null}
      </div>
    </div>
    <p id={`${id}-help`} className={styles.srOnly}>{search
      ? "작품 이름을 쓰면 관련 작품을 보여 드려요. 작품을 고르거나 Enter를 누르면 그 작품 글만 보여 드려요."
      : onSubmit ? "작품 이름을 쓰고 Enter를 누르면 그 작품 글을 보여 드려요."
      : "입력만 가능해요. 검색 기능은 준비 중이에요."}</p>
    {search?.open ? <SearchPanel id={`${id}-panel`} query={value} search={search} /> : null}
    {notice ? <p key={notice.id} className={styles.searchNotice} role="status" onAnimationEnd={onNoticeEnd}>{notice.message}</p> : null}
  </div>;
}

/** 검색 결과가 없을 때 (홈 · 토론방 검색 공용). 마스코트는 피그마가 126×67 로 잘라 둔 그림의 원본 (2026-12). */
export function SearchEmpty({ label }: { label: string }) {
  return <div className={styles.searchEmpty}>
    <img className={styles.searchEmptyMascot} src="/pivot/home/search/empty-mascot@1x.png"
      srcSet="/pivot/home/search/empty-mascot@1x.png 1x, /pivot/home/search/empty-mascot@2x.png 2x, /pivot/home/search/empty-mascot@3x.png 3x"
      alt="" width={126} height={67} />
    <div className={styles.searchEmptyCard} role="status">
      <div className={styles.searchEmptyBody}>
        <p className={styles.searchEmptyTitle}>‘{label}’ 검색어에 대한 결과가 없어요</p>
        <p className={styles.searchEmptyHelp}>작품 이름을 확인하거나 다른 검색어로 다시 검색해 보세요</p>
      </div>
    </div>
  </div>;
}

function HomeSlideImage({ image }: { image: HomeSlideModel["image"] }) {
  const [failed, setFailed] = useState(false);
  return image?.src && !failed
    ? <img className={styles.cardImage} src={image.src} alt={image.alt} loading="lazy" draggable={false}
        width={327} height={408} onError={() => setFailed(true)} />
    : <div className={styles.imagePlaceholder} role="img" data-home-image-state={failed ? "error" : "missing"} aria-label="이미지 준비 중">이미지 준비 중</div>;
}

export function HomeCard({ card, demo, onViewDetail, bookmarks, notice, onNotice, impressions = true, onFirstImageReady, initialSlideIndex = 0, onSlideIndexChange }: {
  card: HomeCardModel; demo: boolean; onViewDetail?: HomeDetailHandler; bookmarks?: BookmarkControls;
  notice?: HomeNotice; onNotice?: (notice: HomeNotice) => void; impressions?: boolean;
  onFirstImageReady?: () => void;
  initialSlideIndex?: number; onSlideIndexChange?: (index: number) => void;
}) {
  const id = useId();
  const track = useRef<HTMLDivElement>(null);
  const article = useRef<HTMLElement>(null);
  const interactions = useInteractions();
  // An entry retry stays available on this mount; later window remounts do not
  // restart the first-slide watchdog after HOME has already become usable.
  const entryImageReady = useRef(onFirstImageReady).current;

  const initial = useRef(Math.max(0, Math.min(initialSlideIndex, card.slides.length - 1))).current;
  const [active, setActive] = useState(initial);
  const [detailRequested, setDetailRequested] = useState(false);
  const [localNotice, setLocalNotice] = useState({ message: "" });
  const localActionNotice = localNotice.message;
  useEffect(() => {
    if (onNotice) return;
    return dismissActionNotice(localNotice.message, () => {
      setLocalNotice(current => current === localNotice ? { message: "" } : current);
    });
  }, [localNotice, onNotice]);
  const actionNotice = notice ? (notice.postId === card.id ? notice.message : "") : localActionNotice;
  function setActionNotice(message: string) {
    if (onNotice) onNotice({ message, postId: card.id });
    else setLocalNotice({ message });
  }
  const slides = orderedHomeSlides(card.slides);
  const serviceCarousel = !demo && slides.some((slide) => !!slide.layout || slide.image?.protected);
  useLayoutEffect(() => {
    if (!serviceCarousel && initial > 0) track.current?.scrollTo({ left: initial * track.current.clientWidth, behavior: "instant" });
  }, [initial, serviceCarousel]);
  const current = Math.max(0, Math.min(active, slides.length - 1));
  const target = { postId: card.id, contentId: card.detailContentId, ...(card.topicId === undefined ? {} : { topicId: card.topicId }), recommendationId: card.recommendationId, recommendationReason: card.recommendationReason };
  const trackSlide = useHomeExposure(article, target, demo, impressions);
  const canLike = !demo && !!interactions && !!card.topicId;
  const reaction = interactions?.reactions.value(target, card);
  const liking = canLike && interactions.reactions.isPending(target, "like");
  async function toggleLike() {
    if (!canLike || liking) return;
    // 좋아요 · 저장은 아이콘이 바로 채워져서 따로 안내하지 않는다 (2026-12 디자이너, 시연 포함). 실패 안내만 남기고,
    // 다시 누르면 남아 있던 실패 안내를 먼저 지운다.
    setActionNotice("");
    try { await interactions.reactions.toggleLike(target, card, "home_feed"); }
    catch (error) { setActionNotice(error instanceof Error ? error.message : "좋아요를 저장하지 못했어요."); }
  }
  function recordSlide(index: number) {
    onSlideIndexChange?.(index);
    trackSlide(index, slides.length);
  }
  const canBookmark = !!bookmarks && (demo ? bookmarks.kind === "demo" : bookmarks.kind === "service" && !!card.topicId);
  const saved = canBookmark && bookmarkValue(bookmarks!, target, card.saved);
  const saving = canBookmark && bookmarkPending(bookmarks, target);
  async function toggleBookmark() {
    if (!canBookmark || !bookmarks || saving) return;
    setActionNotice("");
    if (bookmarks.kind === "demo") { bookmarks.toggle(target); return; }
    try {
      await bookmarks.toggle(target, card.saved);
    } catch (error) {
      setActionNotice(error instanceof Error ? error.message : "저장하지 못했어요. 다시 시도해 주세요.");
    }
  }
  // Only explicit button/keyboard navigation writes scroll position. Native touch
  // and momentum are left to CSS Scroll Snap; onScroll only observes the position.
  function goTo(index: number) {
    const element = track.current;
    if (!element || index < 0 || index >= slides.length) return;
    element.scrollTo({ left: index * element.clientWidth });
  }
  return <article ref={article} className={styles.card} aria-labelledby={`${id}-title`} data-home-post={card.id}>
    {card.notices?.some(notice => notice.code === "DEV_PREVIEW") ? <p className={styles.previewBadge} data-content-preview="">
      {card.notices.filter(notice => notice.code === "DEV_PREVIEW" || notice.code === "REVIEW_REQUIRED").map(notice => notice.message).join(" · ")}
    </p> : null}
    <div className={styles.srOnly}>
      {demo ? <p className={styles.exampleLabel}>시연용 콘텐츠</p> : null}
      <h3 id={`${id}-title`}>{card.title}</h3>
    </div>
    {serviceCarousel ? <ContentCarousel key={card.id} slides={slides} title={card.title} labelledBy={`${id}-title`} scope="home" initialSlideIndex={initial} onSlideChange={recordSlide} onFirstImageReady={entryImageReady} /> : slides.length ? <>
      <div className={styles.carousel} role="region" aria-roledescription="캐러셀" aria-labelledby={`${id}-title`}>
        <div id={`${id}-track`} ref={track} className={styles.slideTrack} tabIndex={0} data-home-track=""
          aria-label="좌우로 슬라이드 탐색" aria-describedby={`${id}-help`}
          onScroll={(event) => {
            const element = event.currentTarget;
            if (element.clientWidth) { const index = Math.round(element.scrollLeft / element.clientWidth); setActive(index); recordSlide(index); }
          }}
          onKeyDown={(event) => {
            if (event.target !== event.currentTarget) return;
            const index = event.key === "ArrowRight" ? current + 1 : event.key === "ArrowLeft" ? current - 1
              : event.key === "Home" ? 0 : event.key === "End" ? slides.length - 1 : null;
            if (index === null) return;
            event.preventDefault(); goTo(index);
          }}>
          {slides.map((slide, index) => <div key={slide.id} className={styles.slide} role="group"
            aria-roledescription="슬라이드" aria-label={`${index + 1} / ${slides.length}`} data-home-slide={slide.id}>
            <figure>
              <HomeEntryImage onReady={index === 0 ? entryImageReady : undefined}>
                <HomeSlideImage key={slide.image?.src ?? "missing"} image={slide.image} />
              </HomeEntryImage>
              <figcaption className={slide.image ? styles.srOnly : styles.summary}>{slide.description}</figcaption>
            </figure>
          </div>)}
        </div>
        <div className={styles.slideControls} role="group" aria-label={`${card.title} 슬라이드 이동`}>
          <button type="button" className={styles.slideButton} aria-label="이전 슬라이드" aria-controls={`${id}-track`}
            disabled={current === 0} onClick={() => goTo(current - 1)}>이전</button>
          <p className={styles.position} aria-live="polite" aria-atomic="true" data-home-position="">
            <span className={styles.srOnly}>현재 슬라이드 </span>{current + 1} / {slides.length}
          </p>
          <button type="button" className={styles.slideButton} aria-label="다음 슬라이드" aria-controls={`${id}-track`}
            disabled={current === slides.length - 1} onClick={() => goTo(current + 1)}>다음</button>
        </div>
        {/* 페이지 숫자 옆 점은 지웠다 (2026-12 디자이너 슬랙 ⑥: 카드 안 요소가 너무 많음). 숫자 · 넘기기 · 이전/다음으로 위치를 안다. */}
        <p id={`${id}-help`} className={styles.srOnly}>좌우로 넘기거나 방향키·이전·다음 버튼으로 탐색하세요. 위아래로 스크롤하면 다른 게시물이 이어져요.</p>
      </div>
    </> : <p className={styles.noSlides} role="status">아직 표시할 슬라이드가 없어요.</p>}
    <div className={styles.actions} role="group" aria-label={`${card.title} 반응 기능`}>
      {([['share', '공유'], ['like', '좋아요'], ['save', '저장']] as const).map(([icon, label]) => {
        const pressed = icon === "save" && canBookmark ? saved : icon === "like" && canLike ? reaction?.liked === true : undefined;
        return <button key={icon} type="button" aria-label={label} aria-disabled={(icon === "save" && canBookmark) || (icon === "like" && canLike) ? undefined : true}
          aria-pressed={pressed}
          aria-busy={(icon === "save" && saving) || (icon === "like" && liking) || undefined} disabled={(icon === "save" && saving) || (icon === "like" && liking)}
          data-demo-bookmark={icon === "save" && canBookmark && demo ? card.detailContentId : undefined}
          data-service-bookmark={icon === "save" && canBookmark && !demo ? card.detailContentId : undefined}
          onClick={() => {
            if (icon === "save" && canBookmark) { void toggleBookmark(); }
            else if (icon === "like" && canLike) { void toggleLike(); }
            else setActionNotice(`${label} 기능은 준비 중이에요. 아직 반영되지 않아요.`);
          }}>
          {/* Pressed keeps the grey circle and fills the icon (2026-12 '추가 수정사항' 3297:24218). */}
          <span className={icon === "share" ? undefined : styles.actionCircle}><img src={`/pivot/home/chrome/${icon}${pressed ? "-on" : ""}.svg`} alt="" width={icon === "share" ? 28 : 24} height={icon === "share" ? 28 : 24} /></span>
        </button>;
      })}
    </div>
    {/* 카드 안 흰 상자 대신 앱 공용 안내 토스트 (화면 아래, 마스코트 위 12px) */}
    {actionNotice ? <p key={noticeKey(notice ?? localNotice)} role="status" className={styles.pendingNotice} data-timed={isTimedNotice(actionNotice) || undefined}>{actionNotice}</p> : null}
    <div className={styles.detail}>
      <button type="button" className={styles.detailButton} data-home-detail={card.detailContentId}
        aria-label={`${card.title} 자세히 보기`} aria-describedby={!onViewDetail ? `${id}-detail-help` : undefined}
        onClick={() => {
          if (onViewDetail) onViewDetail(target);
          else setDetailRequested(true);
        }}><span>자세히 보기<img src="/pivot/home/chrome/detail-arrow.svg" alt="" width={8} height={9} /></span></button>
      {!onViewDetail ? <p id={`${id}-detail-help`} className={detailRequested ? styles.detailHelp : styles.srOnly} role="status">
        {detailRequested ? "자세한 콘텐츠 화면을 준비하고 있어요." : "상세 화면은 준비 중이에요."}
      </p> : null}
    </div>
  </article>;
}

export function HomeFeed({ cards, demo, onViewDetail, bookmarks, notice, onNotice, label = "콘텐츠 피드", impressions = true, onFirstImageReady }: {
  cards: readonly HomeCardModel[]; demo: boolean; onViewDetail?: HomeDetailHandler; bookmarks?: BookmarkControls;
  notice?: HomeNotice; onNotice?: (notice: HomeNotice) => void; label?: string; impressions?: boolean;
  onFirstImageReady?: () => void;
}) {
  const readyFirst = useRef<string | null>(null);
  const firstKey = cards[0] ? JSON.stringify([cards[0].topicId ?? null, cards[0].id]) : null;
  const firstImageReady = useCallback(() => {
    readyFirst.current = firstKey;
    onFirstImageReady?.();
  }, [firstKey, onFirstImageReady]);
  const waitForFirstImage = !!onFirstImageReady && readyFirst.current !== firstKey;
  return <section aria-label={label} className={styles.feed}>
    <h2 className={styles.srOnly}>{label}</h2>
    <WindowedHomeFeed cards={cards} keepFirstMounted={waitForFirstImage} renderCard={({ card, index, initialSlideIndex, onSlideIndexChange }) =>
      <HomeCard card={card} demo={demo} onViewDetail={onViewDetail} bookmarks={bookmarks} notice={notice} onNotice={onNotice} impressions={impressions}
        initialSlideIndex={initialSlideIndex} onSlideIndexChange={onSlideIndexChange} onFirstImageReady={index === 0 && waitForFirstImage ? firstImageReady : undefined} />} />
  </section>;
}

export function HomeStatus({ state, onRetry }: { state: Exclude<HomeState, { status: "ready" }>; onRetry: () => void }) {
  if (state.status === "loading") return <p className={styles.status} role="status">콘텐츠를 불러오고 있어요.</p>;
  if (state.status === "empty") return <p className={styles.status} role="status">아직 표시할 콘텐츠가 없어요.</p>;
  return <section className={styles.status} aria-label={state.status === "error" ? "콘텐츠 불러오기 오류" : "콘텐츠 연결 안내"}>
    <p role={state.status === "error" ? "alert" : "status"}>{state.message}</p>
    {state.status === "error" ? <button type="button" onClick={onRetry} className={styles.button}>다시 시도</button> : null}
  </section>;
}

export function PivotHomeScreen({ state, demo, query, onQueryChange, onSearch, search, searchNotice, onSearchNoticeEnd, onRetry, onLoadMore, onRefresh, onRestart, onViewDetail, onMy, onSaved, onNotifications, bookmarks, onFirstImageReady, preparing = false }: {
  state: HomeState;
  demo: boolean;
  query: string;
  onQueryChange: (value: string) => void;
  onSearch?: (value: string) => void;
  search?: HomeSearchView;
  searchNotice?: SearchNotice | null;
  onSearchNoticeEnd?: () => void;
  onRetry: () => void;
  onLoadMore?: () => void;
  /** 당겨서 새로고침 (피드 맨 위에서 아래로 끌어 놓기). 실패하면 알릴 문구, 아니면 null */
  onRefresh?: () => Promise<string | null>;
  onRestart?: () => void;
  onViewDetail?: HomeDetailHandler;
  onMy?: () => void;
  onSaved?: () => void;
  onNotifications?: () => void;
  bookmarks?: BookmarkControls;
  onFirstImageReady?: () => void;
  preparing?: boolean;
}) {
  // Keep only the latest feedback, at its existing screen or card location.
  const [notice, setNotice] = useState<HomeNotice>({ message: "" });
  useEffect(() => {
    return dismissActionNotice(notice.message, () => {
      setNotice(current => current === notice ? { message: "" } : current);
    });
  }, [notice]);
  function pending(message: string) { setNotice({ message }); }
  const result = search?.result ?? null;
  return <main className={styles.screen} data-home-state={state.status} data-home-demo={demo || undefined} data-search-open={search?.open || undefined} aria-busy={state.status === "loading"}>
    <div className={styles.stickyHeader} data-home-sticky-header="">
      <HomeHeader onNotice={pending} onNotifications={onNotifications} />
      <WorkSearchField value={query} onChange={onQueryChange} onSubmit={onSearch} notice={searchNotice} onNoticeEnd={onSearchNoticeEnd}
        search={search} active={!!search?.open} />
    </div>
    {onRefresh ? <PullToRefresh enabled={state.status === "ready" && !preparing && !search?.open && !result} onRefresh={onRefresh} /> : null}
    {demo ? <aside className={styles.demoNotice} aria-label="시연용 피드 안내">
      <strong>시연용 예시 피드</strong>
      <p>실제 추천 결과가 아니에요. 선택한 답변과 관계없이 같은 예시를 보여드려요.</p>
    </aside> : null}
    {search?.open ? <button type="button" className={styles.searchDim} aria-label="검색 닫기" tabIndex={-1} onClick={search.onBack} /> : null}
    {result && search ? <section aria-labelledby="home-search-results">
      <div className={styles.resultsHeader}>
        <h2 id="home-search-results"><strong>‘{result.label}’</strong> 검색 결과</h2>
        <button type="button" onClick={search.onClose}>검색 결과 닫기</button>
      </div>
      {result.cards.length
        ? <HomeFeed cards={result.cards} demo={demo} onViewDetail={onViewDetail} bookmarks={bookmarks} notice={notice} onNotice={setNotice} label="검색 결과 글" impressions={false} />
        : <SearchEmpty label={result.label} />}
    </section>
      : state.status === "ready" ? <HomeFeed cards={state.home.cards} demo={demo} onViewDetail={onViewDetail} bookmarks={bookmarks} notice={notice} onNotice={setNotice} onFirstImageReady={onFirstImageReady} impressions={!preparing} /> : <HomeStatus state={state} onRetry={onRetry} />}
    {!result && !search?.open && state.status === "ready" && state.pagination && onLoadMore ? <section className={styles.footer} aria-label="추가 콘텐츠" data-home-pagination="">
      {state.pagination.status === "error" ? <p role="alert">{state.pagination.message}</p> : null}
      <button type="button" className={styles.button} onClick={onLoadMore} disabled={state.pagination.status === "loading"} aria-busy={state.pagination.status === "loading"}>
        {state.pagination.status === "loading" ? "콘텐츠를 불러오고 있어요." : state.pagination.status === "error" ? "다음 콘텐츠 다시 시도" : "더 불러오기"}
      </button>
    </section> : null}
    {demo && onRestart ? <footer className={styles.footer}><button type="button" onClick={onRestart} className={styles.button}>처음부터 시연</button></footer> : null}
    <HomeNavigation onMy={onMy} onSaved={onSaved} onNotice={pending} chat={!demo} onViewDetail={onViewDetail} />
    {notice.message && !notice.postId ? <p key={noticeKey(notice)} className={styles.pendingNotice} role="status" data-timed={isTimedNotice(notice.message) || undefined}>{notice.message}</p> : null}
  </main>;
}
