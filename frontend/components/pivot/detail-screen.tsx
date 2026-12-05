"use client";

import { useEffect, useRef, useState } from "react";
import type { DetailArticle, DetailState } from "@/lib/pivot/detail";
import { dismissActionNotice, isTimedNotice, noticeKey } from "@/lib/pivot/action-notice";
import { bookmarkPending, bookmarkValue, type BookmarkControls } from "@/lib/pivot/bookmark-service";
import { ContentCover, ContentMetadata } from "./content-carousel";
import { PublicationSources } from "../publication-sources";
import homeStyles from "./home.module.css";
import styles from "./detail.module.css";
import { useDetailExposure, useInteractions } from "./interaction-context";
import type { ReportSource } from "@/lib/pivot/report";
import { ReportDialog } from "./report-dialog";
import { ChatSheet, DETAIL_CHAT_COPY } from "./chat-sheet";
import { ChatDock } from "./chat-dock";
import chatStyles from "./chat.module.css";

function DetailImage({ article }: { article: DetailArticle }) {
  const [failed, setFailed] = useState(false);
  return article.image?.src && !failed
    ? <img className={styles.cover} src={article.image.src} alt={article.image.alt} width={327} height={408}
        fetchPriority="high" onError={() => setFailed(true)} />
    : <div className={styles.coverPlaceholder} role="img" aria-label="대표 이미지 준비 중">대표 이미지 준비 중</div>;
}

function DetailPublication({ article }: { article: DetailArticle }) {
  const sources = <PublicationSources sources={article.sources} sourceUrl={article.sourceUrl}
    imageSources={article.imageSources} publisher={article.publisher} />;
  const metadata = <ContentMetadata productionType={article.productionType} notices={article.notices}
    publishedAt={article.publishedAt} publisher={article.publisher} />;
  return <footer data-detail-publication="">{article.imageSources === undefined
    ? <>{metadata}{sources}</> : <>{sources}{metadata}</>}</footer>;
}

export function PivotDetailScreen({ state, demo, onBack, onRetry, fromSaved = false, fromActivity = false, bookmarks, reportSource }: {
  state: DetailState; demo: boolean; onBack: () => void; onRetry: () => void;
  fromSaved?: boolean; fromActivity?: boolean; bookmarks?: BookmarkControls;
  reportSource?: ReportSource;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const article = useRef<HTMLElement>(null);
  const readyArticle = state.status === "ready" ? state.article : null;
  const [reportOpen, setReportOpen] = useState(false);
  const closingReport = useRef(false);
  useEffect(() => {
    if (!reportOpen) return;
    const closeOnBack = () => setReportOpen(false);
    window.addEventListener("popstate", closeOnBack);
    return () => window.removeEventListener("popstate", closeOnBack);
  }, [reportOpen]);
  function openReport() {
    if (reportOpen || !readyArticle) return;
    closingReport.current = false;
    window.history.pushState({ ...window.history.state, pivotReportDialog: true }, "");
    setReportOpen(true);
  }
  function closeReport() {
    if (closingReport.current) return;
    closingReport.current = true;
    if (window.history.state?.pivotReportDialog) window.history.back();
    else setReportOpen(false);
  }
  const interactions = useInteractions();
  // check: 체크 아이콘 (더 볼래요 · 그만 볼래요 결과, 시안 3349:29923). 실패 · 준비 중 안내는 아이콘 없이 같은 상자.
  const [noticeState, setNoticeState] = useState<{ message: string; check?: boolean }>({ message: "" });
  const notice = noticeState.message;
  function setNotice(message: string, check = false) { setNoticeState({ message, check }); }
  useEffect(() => {
    return dismissActionNotice(noticeState.message, () => {
      setNoticeState(current => current === noticeState ? { message: "" } : current);
    });
  }, [noticeState]);
  const [feedback, setFeedback] = useState<"more" | "stop" | null>(null);
  const [aiExpanded, setAiExpanded] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const target = state.status === "ready" ? { postId: state.article.postId, contentId: state.article.contentId,
    ...(state.article.topicId === undefined ? {} : { topicId: state.article.topicId }) } : null;
  // 서비스 글에서만 AI 대화를 연다 (시연 화면은 기존 준비 중 안내).
  const anchorContentId = target ? Number(target.contentId) : NaN;
  const chatPlace = !demo && target?.topicId && Number.isSafeInteger(anchorContentId) && anchorContentId > 0
    ? { kind: "detail" as const, topicId: target.topicId, contentId: anchorContentId } : null;
  const initialReaction = state.status === "ready" ? state.article : {};
  const reaction = target ? interactions?.reactions.value(target, initialReaction) : undefined;
  const canReact = !demo && !!target && !!target.topicId && !!interactions;
  const liking = canReact && interactions.reactions.isPending(target, "like");
  const preferring = canReact && interactions.reactions.isPending(target, "preference");
  const selectedFeedback = demo ? feedback : reaction?.preference === "positive" ? "more" : reaction?.preference === "negative" ? "stop" : null;
  const bodyChars = state.status === "ready" ? state.article.sections.reduce((sum, section) => sum + section.paragraphs.reduce((n, text) => n + text.length, 0), 0) : 0;
  const trackSlide = useDetailExposure(article, target, bodyChars, demo);
  async function toggleLike() {
    if (!canReact || liking) return;
    // 좋아요 · 저장은 아이콘이 바로 채워져서 따로 안내하지 않는다 (2026-12 디자이너, 시연 포함). 실패 안내만 남기고,
    // 다시 누르면 남아 있던 실패 안내를 먼저 지운다.
    setNotice("");
    try { await interactions.reactions.toggleLike(target, initialReaction, "detail"); }
    catch (error) { setNotice(error instanceof Error ? error.message : "좋아요를 저장하지 못했어요."); }
  }
  async function chooseFeedback(value: "more" | "stop") {
    if (demo) { setFeedback(feedback === value ? null : value); return; }
    if (!canReact || preferring) return;
    try { await interactions.reactions.choosePreference(target, initialReaction, value === "more" ? "positive" : "negative", "detail"); setNotice("콘텐츠 선호를 반영했어요.", true); }
    catch (error) { setNotice(error instanceof Error ? error.message : "선호를 저장하지 못했어요."); }
  }
  const canBookmark = !!target && !!bookmarks && (demo ? bookmarks.kind === "demo" : bookmarks.kind === "service" && !!target.topicId);
  const initialSaved = state.status === "ready" && state.article.bookmarked === true;
  const saved = canBookmark && bookmarkValue(bookmarks!, target!, initialSaved);
  const saving = canBookmark && bookmarkPending(bookmarks, target!);
  async function toggleBookmark() {
    if (!canBookmark || !bookmarks || !target || saving) return;
    setNotice("");
    if (bookmarks.kind === "demo") { bookmarks.toggle(target); return; }
    try {
      await bookmarks.toggle(target, initialSaved);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "저장하지 못했어요. 다시 시도해 주세요.");
    }
  }
  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, [state.status]);
  return <main className={styles.screen} data-detail-state={state.status} aria-busy={state.status === "loading"}>
    <header className={styles.header}>
      {/* 뒤로 + 화면 이름 '콘텐츠 상세' (2026-12 '추가 수정사항' 3349:29923, 20/700/28) */}
      <div className={styles.lead}>
        <button type="button" className={styles.iconButton} aria-label="뒤로가기" onClick={onBack}>
          <span className={styles.circle}><img src="/pivot/detail/back.svg" alt="" width={24} height={24} /></span>
        </button>
        <p className={styles.headerTitle}>콘텐츠 상세</p>
      </div>
      <div className={styles.actions}>
        <button type="button" className={styles.iconButton} aria-label="콘텐츠 신고" disabled={!readyArticle} onClick={openReport}>
          <span className={styles.circle}><img src="/pivot/report/flag.svg" alt="" width={24} height={24} /></span>
        </button>
        {([['share', '공유'], ['like', '좋아요'], ['save', '저장']] as const).map(([icon, label]) => {
          const pressed = icon === "save" && canBookmark ? saved : icon === "like" && canReact ? reaction?.liked === true : undefined;
          return <button key={icon} type="button" className={styles.iconButton} aria-label={label} aria-disabled={(icon === "save" && canBookmark) || (icon === "like" && canReact) ? undefined : true}
            aria-pressed={pressed}
            aria-busy={(icon === "save" && saving) || (icon === "like" && liking) || undefined} disabled={(icon === "save" && saving) || (icon === "like" && liking)}
            data-demo-bookmark={icon === "save" && canBookmark && demo ? target!.contentId : undefined}
            data-service-bookmark={icon === "save" && canBookmark && !demo ? target!.contentId : undefined}
            onClick={() => {
              if (icon === "save" && canBookmark) { void toggleBookmark(); }
              else if (icon === "like" && canReact) { void toggleLike(); }
              else setNotice(`${label} 기능은 준비 중이에요. 아직 반영되지 않아요.`);
            }}>
            {/* Pressed keeps the grey circle and fills the icon (2026-12 '추가 수정사항' 3297:24909). */}
            <span className={icon === "share" ? styles.plainIcon : styles.circle}>
              <img src={`/pivot/home/chrome/${icon}${pressed ? "-on" : ""}.svg`} alt="" width={icon === "share" ? 28 : 24} height={icon === "share" ? 28 : 24} />
            </span>
          </button>;
        })}
      </div>
    </header>
    <h1 ref={heading} tabIndex={-1} className={homeStyles.srOnly}>{state.status === "ready" ? [state.article.work, state.article.title].filter(Boolean).join(" · ") : "콘텐츠 상세"}</h1>
    {state.status === "ready" ? <article ref={article} aria-label={state.article.title} data-detail-content={state.article.contentId} data-detail-post={state.article.postId}>
      {!demo && state.article.slides?.length ? <ContentCover key={state.article.contentId}
        slides={state.article.slides} title={state.article.title} onSlideChange={(index) => trackSlide(index, state.article.slides!.length)} /> : <DetailImage key={state.article.image?.src ?? "missing"} article={state.article} />}
      <div className={styles.body}>
        {state.article.sections.map((section, index) => <section key={index} className={styles.section}>
          {section.heading ? <h2>{section.heading}</h2> : null}
          {section.paragraphs.map((paragraph, paragraphIndex) => <p key={paragraphIndex}>{paragraph}</p>)}
        </section>)}
        {!demo && state.article.displayMode === "link_excerpt" && state.article.sourceUrl ? <p className={styles.sourceLink}>
          <a href={state.article.sourceUrl} target="_blank" rel="noopener noreferrer">원문에서 계속 읽기</a>
        </p> : null}
        {!demo ? <DetailPublication article={state.article} /> : null}
        {demo || canReact ? <section className={styles.feedback} aria-labelledby="detail-feedback-title">
          <h2 id="detail-feedback-title">이런 글, 더 보고 싶으세요?</h2>
          <div className={styles.feedbackButtons}>
            {([['stop', '그만 볼래요'], ['more', '더 볼래요']] as const).map(([value, label]) =>
              <button key={value} type="button" aria-pressed={selectedFeedback === value} disabled={!demo && preferring} onClick={() => void chooseFeedback(value)}>{label}</button>)}
          </div>
          {demo ? <p className={styles.demoHelp}>Demo 선택 · 실제 추천·저장·서버 전송 없음</p> : null}
          {/* 서비스 화면은 시안대로 버튼 아래 글자 없이 토스트로 알린다. 고른 값은 화면 읽기 프로그램에만 남긴다. */}
          <p role="status" className={demo ? styles.feedbackStatus : homeStyles.srOnly}>{selectedFeedback ? `${demo ? "이 화면에서만 " : ""}‘${selectedFeedback === "more" ? "더 볼래요" : "그만 볼래요"}’를 선택했어요.` : "아직 선택하지 않았어요."}</p>
        </section> : null}
      </div>
    </article> : <section className={styles.status} aria-label="상세 콘텐츠 상태">
      <p role={state.status === "error" ? "alert" : "status"}>{state.status === "loading" ? "글을 불러오고 있어요."
        : state.status === "not-found" ? "요청한 콘텐츠를 찾을 수 없어요."
        : state.status === "empty" ? "아직 준비된 본문이 없어요." : state.message}</p>
      {state.status === "error" ? <button type="button" onClick={onRetry}>다시 시도</button> : null}
      {state.status !== "loading" ? <button type="button" onClick={onBack}>{fromActivity ? "내 활동으로 돌아가기" : fromSaved ? "저장 목록으로 돌아가기" : "Home으로 돌아가기"}</button> : null}
    </section>}
    {/* 상세는 하단바 없음 (2026-12 디자이너 요청 · 시안 3349:29923). AI 바는 홈과 같은 부품(chat-dock)이고
        하단바 자리 대신 화면 아래 34px 위에 뜬다 (styles.dock). */}
    <div className={`${chatStyles.dockLayer} ${styles.dock}`}>
      <ChatDock expanded={aiExpanded} onExpandedChange={setAiExpanded} label="AI 질문 안내" offFace="/pivot/detail/ai.svg"
        prompt="이 콘텐츠에서 어떤 점이 궁금하세요?" opensDialog={!!chatPlace}
        onOpen={() => { if (chatPlace) setChatOpen(true); else setNotice("AI 질문 기능은 준비 중이에요. 질문을 전송하지 않아요."); }} />
    </div>
    {/* 앱 공용 안내 토스트 (home .pendingNotice). 더 볼래요 · 그만 볼래요 결과만 체크 아이콘 (시안 3349:29923) */}
    {notice ? <p key={noticeKey(noticeState)} role="status" className={homeStyles.pendingNotice} data-timed={isTimedNotice(notice) || undefined}>
      {noticeState.check ? <img src="/pivot/detail/toast-check.svg" alt="" width={20} height={20} /> : null}{notice}
    </p> : null}
    {reportOpen && readyArticle ? <ReportDialog contentId={readyArticle.contentId} source={reportSource} demo={demo} onClose={closeReport} /> : null}
    {chatOpen && chatPlace ? <ChatSheet place={chatPlace} copy={DETAIL_CHAT_COPY} onClose={() => setChatOpen(false)} /> : null}
  </main>;
}
