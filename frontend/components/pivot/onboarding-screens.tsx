"use client";
import { Fragment, useEffect, useRef, useState, type Dispatch, type ImgHTMLAttributes } from "react";
import onboardingAssets from "@/lib/pivot/onboarding-assets.json";
import { useDragScroll } from "@/lib/pivot/drag-scroll";
import { q1Choices, canAdvance, isStateComplete, selectionSummary, MAX_CONSUMPTION_TYPES, type OnboardingAction, type OnboardingState, type OnboardingStep } from "@/lib/pivot/onboarding";
import { serviceCatalog, demoCatalog, type OnboardingCatalog } from "@/lib/pivot/onboarding-catalog";
import { QuestionProgress, QuestionTop, WorksQuestion, TagsQuestion, MyQuestionHeader, questionFrameClass, type MyQuestionHeaderProps, type QuestionCopy } from "./onboarding-catalog-screens";
import { HomeHeader } from "./home-screen";
import { PivotFrame, PrimaryButton } from "./pivot-ui";
import { useOnboardingNavigation } from "./use-onboarding-navigation";
import styles from "./onboarding.module.css";

function Asset({ screen, variable, ...props }: { screen: string; variable: string } & ImgHTMLAttributes<HTMLImageElement>) {
  const asset = onboardingAssets.find((item) => item.screen === screen && item.variable === variable);
  if (!asset) throw new Error("Missing local Figma asset: " + screen + "/" + variable);
  return <img src={"/pivot/" + asset.file} alt="" aria-hidden="true" {...props} />;
}
type NavigationProps = { onBack: () => void; onNext: () => void; busy: boolean };
type SubmissionProps = { submitting: boolean; error: string; onSubmit: () => void; recovery?: { label: string; onClick: () => void } };
/** The 관심 분야 screen. manage = My Page 관심분야 관리: the shared back/logo/bell header, the field
 * showing the member's actual anime subscription with no selection or start action. */
export function InterestScreen({ selected, onToggle, onNext, busy, chrome = false, manage }: Omit<NavigationProps, "onBack"> & {
  selected: boolean; onToggle: () => void; chrome?: boolean; manage?: { onBack: () => void; onNotifications?: () => void };
}) {
  const chosen = selected;
  const assetScreen = chosen ? "interest-on" : "interest";
  const artwork = <span className={styles.interestArtwork}><Asset screen={assetScreen} variable="img" width={91.5} height={89.2} /></span>;
  return <PivotFrame decorated={false} chrome={chrome} className={styles.frame}>
    {manage ? <div className={`${styles.myHeader} ${styles.manageHeader}`} data-my-interest-header="">
      {/* 2026-12 디자이너 슬랙 ③: 로고 대신 화면 이름 (시안 1363:6543 '관심 분야 관리', 띄어 씀) */}
      <HomeHeader title="관심 분야 관리" showTitle showMascot={false} onBack={manage.onBack} onNotifications={manage.onNotifications} />
    </div> : <header className={styles.interestHeader}>
      <Asset screen={assetScreen} variable="img4Vectorized" width={104} height={20.7859} alt="me;nu" aria-hidden={undefined} />
    </header>}
    <section className={styles.interestBody} aria-labelledby="interest-heading">
      <h1 id="interest-heading" tabIndex={-1}>관심 분야를<br /><em>선택</em>해주세요</h1>
      <p className={styles.interestDescription}>지금은 애니메이션부터 시작할 수 있어요</p>
      <div className={styles.interestCards}>
        {manage
          ? <div className={[styles.interestCard, selected ? styles.selected : "", styles.fixedCard].join(" ")}>
            {artwork}<strong>애니메이션</strong><span className={styles.badge}>{selected ? "선택중" : "미가입"}</span>
          </div>
          : <label className={[styles.interestCard, selected ? styles.selected : ""].join(" ")}>
            <input type="checkbox" aria-label="애니메이션" checked={selected} onChange={onToggle} disabled={busy} />
            {artwork}<strong>애니메이션</strong><span className={styles.badge}>{selected ? "선택 완료" : "선택 가능"}</span>
          </label>}
        <div className={styles.upcoming} aria-label="추가 예정 분야">
          <Asset screen={assetScreen} variable={chosen ? "img1" : "img2"} width={52} height={52} />
          <strong>추가 예정</strong>
        </div>
      </div>
      {/* 도움말 전구: 온보딩은 2026-12 최종 시안 1727:7006 그림, 관심 분야 관리는 옛 그림 그대로 */}
      <div className={styles.hint}><Asset screen={assetScreen} variable={manage ? (chosen ? "img2" : "img1") : "bulb"} width={32} height={32} />
        <p role={manage ? "status" : undefined}>{manage ? selected ? "이미 애니메이션을 탐색중입니다" : "가입된 애니메이션 관심 분야가 없어요."
          : "분야를 선택한 뒤 취향을 고를 수 있어요"}</p></div>
    </section>
    {!manage && <div className={styles.actions}><PrimaryButton disabled={!selected || busy} onClick={onNext}>애니메이션 선택하고 시작하기</PrimaryButton></div>}
  </PivotFrame>;
}
/** Q3 (2026-11 design): 1~6 answers in the order they are tapped. A chosen card shows its rank in a badge;
 * taking one out moves the later ranks up. */
export function QuestionScreen({ values, onToggle, onBack, onNext, busy, chrome = false, copy, myHeader }: NavigationProps & { values: readonly string[]; onToggle: (value: string) => void; chrome?: boolean; copy?: QuestionCopy; myHeader?: MyQuestionHeaderProps }) {
  const screen = "q1" + (values.length ? "-on" : "");
  return <PivotFrame decorated={false} chrome={chrome} className={questionFrameClass(copy)}>
    <QuestionTop>
      {myHeader ? <MyQuestionHeader {...myHeader} /> : null}
      <QuestionProgress step={3} onBack={onBack} busy={busy} />
      <div className={copy ? `${styles.questionBody} ${styles.compactTop}` : styles.questionBody}>
        <h1 id="question-heading" tabIndex={-1}><span>Q3.</span>{copy?.heading ?? "주로 어떤 정보를 찾나요?"}</h1>
        <p className={styles.questionDescription}>{copy?.description ?? <>가장 많이 찾는 것 순서대로 선택해 주세요<br />1개만 선택해도 되고 {MAX_CONSUMPTION_TYPES}개 다 선택해도 됩니다</>}</p>
      </div>
    </QuestionTop>
    <section className={styles.questionChoices} aria-labelledby="question-heading">
      <div className={styles.hintSlot}>{copy?.hint}</div>
      <fieldset className={styles.q1Grid}>
        <legend className={styles.srOnly}>Q3 주로 찾는 정보를 많이 찾는 순서대로 최대 {MAX_CONSUMPTION_TYPES}개 선택</legend>
        {q1Choices.map((choice) => {
          const rank = values.indexOf(choice.id) + 1;
          return <label key={choice.id} className={[styles.choice, styles.q1Card, rank ? styles.selected : ""].join(" ")}>
            <input type="checkbox" name="consumptionTypes" aria-label={choice.lines.join(" ") + (rank ? `, ${rank}순위` : "")} value={choice.id} checked={rank > 0} onChange={() => onToggle(choice.id)} disabled={busy} />
            {rank > 0 && <span className={styles.rank} aria-hidden="true" data-rank={rank}>{rank}</span>}
            <Asset screen={screen} variable={choice.asset} width={70} height={70} />
            <span>{choice.lines.map((line, index) => <Fragment key={line}>{index > 0 && <br />}{line}</Fragment>)}</span>
          </label>;
        })}
      </fieldset>
    </section>
    <div className={styles.actions}><PrimaryButton disabled={!values.length || busy} onClick={onNext}>선택 완료</PrimaryButton></div>
  </PivotFrame>;
}
/** The result screens' background shapes (onboarding and the My Page taste edit). */
export function ResultDecorations() {
  return <div className={styles.resultDecorations} aria-hidden="true">
    <Asset screen="result" variable="img" className={styles.sideDecoration} width={247} height={254} />
    <Asset screen="result" variable="img1" className={styles.topDecoration} width={380} height={380} />
  </div>;
}
/** The mascot over the "추천 기준" card: one row per kind of answer, one chip per answer (2026-11 design). */
export function ResultCriteria({ state, title, label }: { state: OnboardingState; title: string; label: string }) {
  const summary = selectionSummary(state);
  const dragScroll = useDragScroll<HTMLUListElement>();
  const chosen = state.preferenceOptions.filter(tag => state.preferenceTagIds.includes(tag.tagId));
  const rows: [string, string[]][] = [
    ["관심 작품", state.favoriteWorks.map(work => work.name)],
    ["선호 장르", chosen.filter(tag => tag.kind === "genre").map(tag => tag.label)],
    ["선호 소재", chosen.filter(tag => tag.kind === "theme").map(tag => tag.label)],
    ["주로 찾는 정보", summary.consumption],
  ];
  return <>
    <div className={styles.resultMascot}><Asset screen="result" variable="imgImage28" /></div>
    <div className={styles.summary} aria-label={label}>
      <div className={styles.summaryIntro}><h2>{title}</h2><p>선택해주신 3가지 답변을 바탕으로 콘텐츠를 추천할게요</p></div>
      <div className={styles.summaryRows}>
        {rows.map(([name, values]) => <div key={name} className={styles.summaryRow}><span className={styles.summaryLabel}>{name}</span>
          <ul className={styles.summaryChips} {...dragScroll}>{values.map((value, index) => <li key={index} className={styles.answerTag}>{value}</li>)}</ul></div>)}
      </div>
    </div>
  </>;
}
export function ResultScreen({ state, onReselect, busy, mode, onRestart, onDemoHome, chrome = false, submission }: { state: OnboardingState; onReselect: () => void; busy: boolean; mode: "demo" | "service" | "preview"; onRestart?: () => void; onDemoHome?: () => void; chrome?: boolean; submission?: SubmissionProps }) {
  const [homeNotice, setHomeNotice] = useState(false);
  return <PivotFrame decorated={false} chrome={chrome} className={styles.frame}>
    <ResultDecorations />
    <section className={styles.resultBody} aria-labelledby="result-heading">
      {mode !== "service" && <p className={styles.resultMode}>선택 답변 미리보기 · 피드 연결 대기</p>}
      <h1 id="result-heading" tabIndex={-1}>취향에 맞는<br />피드가 준비됐어요!</h1>
      <ResultCriteria state={state} title="초기 추천 기준" label="선택 답변 요약" />
      {/* 2026-12 '추가 수정사항' 3436:16195 (디자이너 슬랙 ⑨): 기준 상자 16px 아래 14/400/20 회색 가운데 두 줄 */}
      <p className={styles.resultHint} data-result-hint="">마이페이지 [내 피드 취향 조정하기] 에서<br />언제든 다시 선택 가능합니다</p>
      {mode !== "service" && <p className={styles.connectionNotice}>{mode === "demo" ? "시연용 결과예요. " : ""}실제 추천 피드·가입·서버 저장은 아직 연결되지 않았어요.</p>}
    </section>
    {/* 3436:16195: '콘텐츠 보러가기' 아래 16px 에 '다시 선택하기' (12/2 시안까지는 위였음) */}
    <div className={`${styles.actions} ${styles.resultActions}`}>
      <PrimaryButton disabled={!isStateComplete(state) || busy || (mode === "service" && (!submission || !!submission.recovery))} onClick={() => {
        if (mode === "service") submission?.onSubmit();
        else if (mode === "demo" && onDemoHome) onDemoHome(); else setHomeNotice(true);
      }} aria-describedby="home-feedback">{mode === "service" && submission?.submitting ? "가입을 완료하고 있어요…" : "콘텐츠 보러가기"}</PrimaryButton>
      <p id="home-feedback" className={styles.homeFeedback} role={submission?.error ? "alert" : "status"} aria-live="polite">{mode === "service" ? submission?.error || (submission?.submitting ? "가입 정보를 저장하고 있어요." : "") : homeNotice ? "새 Home 화면 연결을 기다리고 있어요. 가입이나 서버 저장은 진행되지 않았어요." : ""}</p>
      <button type="button" className={styles.reselect} onClick={onReselect} disabled={busy}>다시 선택하기</button>
      {mode === "service" && submission?.recovery && <button type="button" className={styles.restart} onClick={submission.recovery.onClick} disabled={busy}>{submission.recovery.label}</button>}
      {onRestart && <button type="button" className={styles.restart} onClick={onRestart}>처음부터 시연</button>}
    </div>
  </PivotFrame>;
}
// catalog: the temporary My Page taste edit (/pivot/taste) searches through its member-only copy of the APIs.
// copy: that edit's own words and hint boxes for Q1~Q3 (taste-hints.tsx); onboarding keeps its own.
export function OnboardingFlow({ state, dispatch, onExit, exitStep, mode, onRestart, onDemoHome, chrome = false, submission, catalog, copy, myHeader }: { state: OnboardingState; dispatch: Dispatch<OnboardingAction>; onExit: () => void; /** 이 단계에서 뒤로 = onExit (기본 interest, 취향 수정은 q1) */ exitStep?: OnboardingStep; mode: "demo" | "service" | "preview"; onRestart?: () => void; onDemoHome?: () => void; chrome?: boolean; submission?: SubmissionProps; catalog?: OnboardingCatalog; copy?: Partial<Record<"q1" | "q2" | "q3", QuestionCopy>>; myHeader?: MyQuestionHeaderProps }) {
  const region = useRef<HTMLDivElement>(null);
  const navigation = useOnboardingNavigation(state, dispatch, onExit, exitStep);
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: "instant" });
    (region.current?.querySelector<HTMLHeadingElement>("#question-heading") ?? region.current?.querySelector<HTMLHeadingElement>("h1"))?.focus({ preventScroll: true });
  }, [state.step]);
  const busy = navigation.busy || (mode === "service" && submission?.submitting === true);
  const shared = { onBack: navigation.back, onNext: navigation.advance, busy, chrome, myHeader };
  const catalogProps = { ...shared, state, dispatch, catalog: catalog ?? (mode === "service" ? serviceCatalog : demoCatalog), demo: mode !== "service", message: submission?.error };
  return <div ref={region} className={styles.flow}>
    {state.step === "interest" ? <InterestScreen {...shared} selected={state.interest === "animation"} onToggle={() => dispatch({ type: "toggle-interest" })} />
      : state.step === "q1" ? <WorksQuestion {...catalogProps} copy={copy?.q1} />
      : state.step === "q2" ? <TagsQuestion {...catalogProps} copy={copy?.q2} />
      : state.step === "q3" ? <QuestionScreen {...shared} values={state.consumptionTypes} onToggle={(value) => dispatch({ type: "toggle-consumption", value })} copy={copy?.q3} />
      : <ResultScreen state={state} onReselect={navigation.reselect} busy={busy} mode={mode} onRestart={onRestart} onDemoHome={onDemoHome} chrome={chrome} submission={submission} />}
    <span className={styles.srOnly} role="status" aria-live="polite">{navigation.busy ? "다음 화면으로 이동 중" : canAdvance(state) ? "선택 완료. 다음 단계로 이동할 수 있어요." : ""}</span>
  </div>;
}
