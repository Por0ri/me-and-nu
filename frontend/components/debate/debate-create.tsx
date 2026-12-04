"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { usePivotSession } from "@/components/pivot/pivot-session";
import { createDebate, searchWorks } from "@/lib/debate/client";
import { DEBATE_RULES } from "@/lib/debate/rules";
import type { DebateWorkOption } from "@/lib/debate/types";
import { DebateHomeHeader, DebateScreen, errorText, useToast } from "./debate-chrome";
import { CloseIcon } from "./debate-icons";
import { ConfirmDialog, DebateGuide, useSwipeRow } from "./debate-parts";
import styles from "./debate.module.css";

/*
 * 주제 올리기 (2026-11-23 시안 + 사용자 지시):
 *  - 애니메이션 이름은 우리 작품 목록에서 검색해 고른다 (2개까지, 2026-11-25 시안).
 *  - 설명은 100자, 투표 선택지는 8자까지 (2026-11-25 시안). 선택지 칸 안내는 '후보 (최대 8자)'.
 *  - 선택지는 2~4개 (2026-11-30 시안): '선택지 추가'로 3·4번 줄을 더한다. 1·2번 X 는 글자만 지우고, 더한 3·4번 X 는
 *    그 줄을 없앤다 (2026-11-30 사용자 결정). 비워 둔 3·4번 줄은 올릴 때 뺀다.
 *  - 하나라도 쓰면 '임시 저장'이, 필수 칸(작품·제목·선택지 1·2번)을 다 채우면 '주제 올리기'도 켜진다 (2026-11-25 시안).
 *    올리기·임시 저장 모두 확인 창을 거친다.
 *  - 임시 저장은 이 브라우저에 회원별로 남는다 (다른 기기에서는 보이지 않는다). 다시 들어오면 불러오고, 올리면 지운다.
 */

type Draft = { works: DebateWorkOption[]; title: string; description: string; sides: string[] };
/** 선택지 한 줄. key 는 줄을 지워도 다른 줄의 입력칸이 바뀌지 않게 붙이는 번호 */
type SideRow = { key: number; text: string };
const DRAFT_PREFIX = "pivot.debate-draft.";
/** 작품 검색 후보는 3개까지 보여 준다 (2026-11-25 사용자 요청, 전에는 5개) */
const WORK_OPTIONS_MAX = 3;

/** 저장해 둔 값을 지금 화면 모양으로 읽는다. 선택지가 2개 고정이던 때(sideA · sideB)의 임시 저장도 읽는다 (2026-11-30).
 *  모양이 다르면(손으로 바뀐 값 등) 불러오지 않는다. 화면이 오류로 멈추지 않게 칸마다 본다. */
export function toDraft(value: unknown): Draft | null {
  if (!value || typeof value !== "object") return null;
  const draft = value as Record<string, unknown>;
  const sides: unknown[] = Array.isArray(draft.sides) ? draft.sides : [draft.sideA, draft.sideB];
  const worksOk = Array.isArray(draft.works) && draft.works.every((work: unknown) => {
    const row = work as Partial<DebateWorkOption> | null;
    return !!row && typeof row === "object" && Number.isSafeInteger(row.entityId) && typeof row.name === "string"
      && Array.isArray(row.aliases) && row.aliases.every((alias) => typeof alias === "string");
  });
  const sidesOk = sides.length >= DEBATE_RULES.sidesMin && sides.length <= DEBATE_RULES.sidesMax && sides.every((side) => typeof side === "string");
  if (typeof draft.title !== "string" || typeof draft.description !== "string" || !worksOk || !sidesOk) return null;
  return { works: draft.works as DebateWorkOption[], title: draft.title, description: draft.description, sides: sides as string[] };
}

function draftStore(userId: number | null) {
  const key = userId === null ? null : DRAFT_PREFIX + userId;
  return {
    read(): Draft | null {
      if (!key) return null;
      try {
        return toDraft(JSON.parse(window.localStorage.getItem(key) ?? "null"));
      } catch { return null; }
    },
    write(draft: Draft): boolean {
      if (!key) return false;
      try { window.localStorage.setItem(key, JSON.stringify(draft)); return true; } catch { return false; }
    },
    clear() {
      if (!key) return;
      try { window.localStorage.removeItem(key); } catch { /* 저장소가 막혀 있으면 지울 것도 없다 */ }
    },
  };
}

export function DebateCreate() {
  const router = useRouter();
  const { state } = usePivotSession();
  const session = state.session;
  const userId = session?.authenticated === true && typeof session.user?.id === "number" ? session.user.id : null;
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const nextRowKey = useRef<number>(DEBATE_RULES.sidesMin);
  const [sides, setSides] = useState<SideRow[]>(() => Array.from({ length: DEBATE_RULES.sidesMin }, (_, key) => ({ key, text: "" })));
  // '선택지 추가'로 더한 줄의 입력칸으로 바로 옮겨 간다
  const [focusRow, setFocusRow] = useState<number | null>(null);
  const [works, setWorks] = useState<DebateWorkOption[]>([]);
  const [workText, setWorkText] = useState("");
  const [workOptions, setWorkOptions] = useState<{ text: string; rows: DebateWorkOption[] }>({ text: "", rows: [] });
  const [confirm, setConfirm] = useState<"draft" | "submit" | null>(null);
  const [guideOpen, setGuideOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [toast, showToast] = useToast();
  const restored = useRef(false);
  const ids = useId();
  // 고른 작품 칩 줄: 이름이 길어도 가로 한 줄로 두고 옆으로 밀어서 본다 (2026-11-25)
  const pickedSwipe = useSwipeRow<HTMLUListElement>();

  // 임시 저장한 글이 있으면 처음 한 번 불러온다 (로그인 정보를 읽은 뒤).
  useEffect(() => {
    if (restored.current || userId === null) return;
    restored.current = true;
    const draft = draftStore(userId).read();
    if (!draft) return;
    // 상한을 줄여서(선택지 20 → 12 → 8자, 설명 200 → 100자, 작품 3 → 2개) 그 전에 저장한 글은 더 길 수 있다. 서버처럼 글자 단위로 자른다.
    const clip = (text: string, max: number) => Array.from(text).slice(0, max).join("");
    setWorks(draft.works.slice(0, DEBATE_RULES.worksMax));
    setTitle(draft.title);
    setDescription(clip(draft.description, DEBATE_RULES.descriptionMax));
    setSides(draft.sides.map((text) => ({ key: nextRowKey.current++, text: clip(text, DEBATE_RULES.sideLabelMax) })));
    showToast("임시 저장한 내용을 불러왔어요.", "done");
  }, [userId, showToast]);

  useEffect(() => {
    if (focusRow === null) return;
    document.getElementById(`${ids}-side-${focusRow}`)?.focus();
    setFocusRow(null);
  }, [focusRow, ids]);
  const setSide = (key: number, text: string) => setSides((rows) => rows.map((row) => (row.key === key ? { ...row, text } : row)));
  const addSide = () => {
    if (sides.length >= DEBATE_RULES.sidesMax) return;
    const key = nextRowKey.current++;
    setSides((rows) => [...rows, { key, text: "" }]);
    setFocusRow(key);
  };
  const removeSide = (key: number) => setSides((rows) => rows.filter((row) => row.key !== key));

  const typed = workText.trim();
  useEffect(() => {
    if (!typed) return;
    let alive = true;
    const timer = setTimeout(() => {
      searchWorks(typed).then((rows) => { if (alive) setWorkOptions({ text: typed, rows }); }, () => undefined);
    }, 200);
    return () => { alive = false; clearTimeout(timer); };
  }, [typed]);
  const options = typed && workOptions.text === typed
    ? workOptions.rows.filter((option) => !works.some((work) => work.entityId === option.entityId)).slice(0, WORK_OPTIONS_MAX)
    : [];
  const full = works.length >= DEBATE_RULES.worksMax;
  const addWork = (work: DebateWorkOption) => {
    setWorks((current) => current.some((item) => item.entityId === work.entityId) || current.length >= DEBATE_RULES.worksMax ? current : [...current, work]);
    setWorkText("");
  };
  const removeWork = (entityId: number) => setWorks((current) => current.filter((work) => work.entityId !== entityId));

  // 올릴 선택지: 1·2번은 꼭, 3·4번은 적은 줄만 (비워 둔 줄은 뺀다)
  const typedSides = sides.map((row) => row.text.trim());
  const chosenSides = typedSides.filter((text, index) => index < DEBATE_RULES.sidesMin || text !== "");
  const named = chosenSides.filter(Boolean).map((text) => text.toLowerCase());
  const sameSides = new Set(named).size !== named.length;
  const ready = works.length > 0 && title.trim() !== "" && chosenSides.every(Boolean) && !sameSides && !submitting;
  const empty = works.length === 0 && !title.trim() && !description.trim() && typedSides.every((text) => !text);

  const saveDraft = () => {
    setConfirm(null);
    const saved = draftStore(userId).write({ works, title, description, sides: sides.map((row) => row.text) });
    showToast(saved ? "임시 저장했어요. 나중에 이어서 작성할 수 있어요." : "이 브라우저에서는 임시 저장을 할 수 없어요.", saved ? "done" : "info");
  };
  const submit = async () => {
    setConfirm(null);
    if (!ready) return;
    setSubmitting(true);
    setError(null);
    try {
      await createDebate({ title, description, sides: chosenSides, workIds: works.map((work) => work.entityId) });
      draftStore(userId).clear();
      router.push("/pivot/debate/activity?tab=mine&created=1");
    } catch (reason) {
      setError(errorText(reason));
      setSubmitting(false);
    }
  };
  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (ready) setConfirm("submit");
  };
  const closeConfirm = useCallback(() => setConfirm(null), []);
  const closeGuide = useCallback(() => setGuideOpen(false), []);

  return <DebateScreen label="토론 주제 올리기">
    <DebateHomeHeader title="주제 올리기" onGuide={() => setGuideOpen(true)} back={() => router.push("/pivot/debate/activity?tab=mine")} />
    <form className={styles.createForm} onSubmit={onSubmit} noValidate>
      <div className={styles.field}>
        <label className={styles.label} htmlFor={`${ids}-work`}>애니메이션 이름 <span className={styles.required} aria-hidden="true">*</span></label>
        <div className={styles.workSearch}>
          <input id={`${ids}-work`} className={styles.input} value={workText} onChange={(event) => setWorkText(event.target.value)}
            placeholder={full ? `작품은 최대 ${DEBATE_RULES.worksMax}개까지 고를 수 있어요` : "관련 애니메이션 이름을 입력해주세요"} disabled={full}
            autoComplete="off" role="combobox" aria-expanded={options.length > 0} aria-controls={`${ids}-works`} aria-required="true"
            onKeyDown={(event) => {
              // 한글 입력을 끝내는 Enter 는 고르기가 아니다. 후보가 있으면 첫 번째를 고른다.
              if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); if (options[0]) addWork(options[0]); }
            }} />
          {options.length > 0 ? <ul id={`${ids}-works`} className={styles.workOptions} role="listbox" aria-label="작품 후보">
            {options.map((option) => <li key={option.entityId} role="option" aria-selected={false}>
              <button type="button" onClick={() => addWork(option)}>{option.name}</button>
            </li>)}
          </ul> : null}
        </div>
        {works.length > 0 ? <ul className={`${styles.pickedWorks} ${styles.swipe}`} aria-label="고른 작품" {...pickedSwipe}>
          {/* 온보딩에서 작품 고를 때의 칩과 같은 모양 (2026-12 최종 시안 3040:23724): 진한 테두리 · 연보라 바탕 · 12px 채운 X */}
          {works.map((work) => <li key={work.entityId}><span>{work.name}</span>
            <button type="button" aria-label={`${work.name} 빼기`} onClick={() => removeWork(work.entityId)}>
              <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M7.48492 6.0003L10.4548 8.97015L8.96985 10.4551L6 7.48523L3.03015 10.4551L1.54523 8.97015L4.51508 6.0003L1.54523 3.03046L3.03015 1.54553L6 4.51538L8.96985 1.54553L10.4548 3.03046L7.48492 6.0003Z" fill="currentColor" /></svg>
            </button>
          </li>)}
        </ul> : null}
        {typed && workOptions.text === typed && options.length === 0 && !full
          ? <p className={styles.fieldHelp}>목록에 맞는 작품이 없어요. 다른 이름으로 찾아보세요.</p>
          : <p className={styles.fieldHelp}>{DEBATE_RULES.worksMax}개까지 고를 수 있어요 ({works.length}/{DEBATE_RULES.worksMax})</p>}
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={`${ids}-title`}>주제 제목 <span className={styles.required} aria-hidden="true">*</span></label>
        <p className={`${styles.fieldHelp} ${styles.titleHelp}`} id={`${ids}-title-help`}>주제의 배경, 비교 포인트, 토론하고 싶은 관점을 간단히 적어주세요</p>
        <input id={`${ids}-title`} className={styles.input} value={title} maxLength={DEBATE_RULES.titleMax} aria-required="true"
          aria-describedby={`${ids}-title-help ${ids}-title-example`}
          onChange={(event) => setTitle(event.target.value)} placeholder={`토론 주제를 입력해주세요 (최대 ${DEBATE_RULES.titleMax}자)`} />
        <p className={styles.fieldHelp} id={`${ids}-title-example`}>ex) 나루토와 사스케, 최종 승자는?</p>
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={`${ids}-description`}>부가 설명 <small>(선택)</small></label>
        <p className={styles.fieldHelp}>주제에 대한 간단한 설명을 입력해주세요 (최대 {DEBATE_RULES.descriptionMax}자)</p>
        <div className={styles.textareaBox}>
          <textarea id={`${ids}-description`} className={styles.textarea} value={description} maxLength={DEBATE_RULES.descriptionMax}
            onChange={(event) => setDescription(event.target.value)} placeholder={`주제에 대한 간단한 설명을 입력해주세요 (최대 ${DEBATE_RULES.descriptionMax}자)`} />
          <span className={styles.counter} aria-hidden="true">{description.length} / {DEBATE_RULES.descriptionMax}</span>
        </div>
      </div>

      <fieldset className={styles.field}>
        <legend className={styles.label}>투표 선택지 <span className={styles.required} aria-hidden="true">*</span></legend>
        <p className={styles.fieldHelp}>선택지는 최대 {DEBATE_RULES.sidesMax}개까지 적을 수 있어요</p>
        {sides.map((row, index) => {
          const added = index >= DEBATE_RULES.sidesMin;
          return <div key={row.key} className={styles.choiceRow}>
            <label className={styles.choiceTag} htmlFor={`${ids}-side-${row.key}`}>선택지 {index + 1}</label>
            <div className={styles.choiceInput}>
              <input id={`${ids}-side-${row.key}`} value={row.text} maxLength={DEBATE_RULES.sideLabelMax} onChange={(event) => setSide(row.key, event.target.value)}
                placeholder={`후보 (최대 ${DEBATE_RULES.sideLabelMax}자)`} aria-required={!added} />
              {added
                ? <button type="button" aria-label={`선택지 ${index + 1} 빼기`} onClick={() => removeSide(row.key)}><CloseIcon size={16} /></button>
                : row.text ? <button type="button" aria-label={`선택지 ${index + 1} 지우기`} onClick={() => setSide(row.key, "")}><CloseIcon size={16} /></button> : null}
            </div>
          </div>;
        })}
        {sides.length < DEBATE_RULES.sidesMax ? <button type="button" className={styles.choiceAdd} onClick={addSide}>선택지 추가</button> : null}
        {sameSides ? <p className={styles.fieldError}>선택지는 서로 달라야 해요.</p> : null}
      </fieldset>

      {error ? <p className={styles.fieldError} role="alert">{error}</p> : null}
      <div className={styles.createButtons}>
        <button type="button" className={styles.draftButton} disabled={empty} onClick={() => setConfirm("draft")}>임시 저장</button>
        <button type="submit" className={styles.submitButton} disabled={!ready}>{submitting ? "올리는 중…" : "주제 올리기"}</button>
      </div>
    </form>
    {confirm === "draft" ? <ConfirmDialog title="임시 저장할까요?" body={"지금까지 작성한 내용이 저장돼요.\n나중에 이어서 작성할 수 있어요."}
      confirmLabel="저장하기" onConfirm={saveDraft} onCancel={closeConfirm} /> : null}
    {confirm === "submit" ? <ConfirmDialog title="주제를 올릴까요?"
      body={`주제를 올리면 ${DEBATE_RULES.votingDays}일 동안 투표를 받아요.\n${DEBATE_RULES.voteThreshold}표를 달성하면 채팅방이 열려요.\n등록 후에는 수정할 수 없어요.`}
      confirmLabel="올리기" onConfirm={() => void submit()} onCancel={closeConfirm} /> : null}
    {guideOpen ? <DebateGuide onClose={closeGuide} /> : null}
    {toast}
  </DebateScreen>;
}
