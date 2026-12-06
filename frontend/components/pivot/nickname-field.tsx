"use client";
// The nickname box shared by onboarding and the My Page profile edit (2026-11 design), so both keep one rule:
// 2~20 Korean (jamo too), English or digit characters, the broken part of the rule in red, words that pass for the
// operator or me;nu, and the duplicate check.
// Place it inside the onboarding .profileField card, whose rules style the label, input and lines.
import { useEffect, useState } from "react";
import { isReservedNickname, NICKNAME_BANNED_MESSAGE, NICKNAME_MAX, NICKNAME_TAKEN_MESSAGE, nicknameProblem, nicknameRuleBreaks, type NicknameCheck } from "@/lib/pivot/onboarding-service";
import styles from "./onboarding.module.css";

export type NicknameCheckRequest = (nickname: string, signal: AbortSignal) => Promise<NicknameCheck>;

/** Whether the typed nickname can be used: the rule, words that pass for the operator or me;nu (blocked at once,
 * 2026-12-06), then the duplicate check 0.3 s after typing stops. Without a check, or when it fails (the backend may
 * not have it yet), nothing else is blocked; saving checks again. `own` (the member's current nickname) is neither
 * asked about nor marked, so a member whose name predates the reserved words can still change only the photo. */
export function useNicknameStatus(typed: string, check?: NicknameCheckRequest, own?: string) {
  const valid = !nicknameProblem(typed);
  // 운영자 · me;nu 로 오해할 낱말은 서버에 묻지 않고 바로 막는다 (서버도 같은 목록으로 banned 를 준다)
  const reserved = valid && typed !== own && isReservedNickname(typed);
  const skip = !check || typed === own || reserved;
  const [checked, setChecked] = useState<{ nickname: string; reason: "taken" | "banned" | null } | null>(null);
  useEffect(() => {
    if (!valid || skip) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      check!(typed, abort.signal)
        .then(result => {
          if (abort.signal.aborted) return;
          const reason = !result.available && (result.reason === "taken" || result.reason === "banned") ? result.reason : null;
          setChecked({ nickname: typed, reason });
        })
        .catch(() => { if (!abort.signal.aborted) setChecked({ nickname: typed, reason: null }); });
    }, 300);
    return () => { clearTimeout(timer); abort.abort(); };
  }, [typed, valid, skip, check]);
  const reason = reserved ? "banned" : !skip && checked?.nickname === typed ? checked.reason : null;
  // 막는 까닭의 안내: 다른 회원이 쓰는 닉네임이거나, 욕설 · 선정적인 말 (2026-11-25) 이나 운영자 · me;nu 로 오해할 낱말
  // (2026-12-06) 이 들어 있을 때. 없으면 빈 글
  const problem = reason === "taken" ? NICKNAME_TAKEN_MESSAGE : reason === "banned" ? NICKNAME_BANNED_MESSAGE : "";
  return { valid, taken: reason === "taken", banned: reason === "banned", problem,
    ready: valid && (skip || checked?.nickname === typed) && !reason, breaks: nicknameRuleBreaks(typed) };
}

/** Label, input with n/20 (no hard cap, so going over shows a red "2~20자" instead of keys silently doing nothing),
 * the rule with its broken part in red, and the error line. */
export function NicknameField({ id, value, onChange, breaks, error }: {
  id: string; value: string; onChange: (value: string) => void; breaks: { length: boolean; characters: boolean }; error: string;
}) {
  return <>
    <label htmlFor={id}>닉네임</label>
    <div className={styles.profileInput}>
      <input id={id} name="nickname" autoComplete="nickname" value={value} required onChange={(event) => onChange(event.target.value)}
        aria-invalid={breaks.length || breaks.characters || !!error} aria-describedby="nickname-hint nickname-error" />
      <span className={styles.profileCount} aria-hidden="true">{`${[...value].length}/${NICKNAME_MAX}`}</span>
    </div>
    <p id="nickname-hint"><span className={breaks.length ? styles.profileRuleBroken : undefined}>2~20자</span>, <span className={breaks.characters ? styles.profileRuleBroken : undefined}>공백·특수문자 제외</span></p>
    <p id="nickname-error" className={styles.fieldError} role="alert">{error}</p>
  </>;
}
