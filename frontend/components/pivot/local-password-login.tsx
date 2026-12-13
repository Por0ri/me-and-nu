"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { loginLocalAccount } from "@/lib/pivot/local-login";
import { PrimaryButton } from "./pivot-ui";
import styles from "./pivot.module.css";

export function LocalPasswordLogin({ disabled, onSuccess }: { disabled: boolean; onSuccess: () => void }) {
  const [email, setEmail] = useState("local-demo@example.com");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => { request.current?.abort(); request.current = null; }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || request.current || !email.trim() || password.length < 8 || password.length > 128) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); setMessage("");
    try {
      await loginLocalAccount({ email, password }, { signal: controller.signal });
      if (request.current !== controller || controller.signal.aborted) return;
      setPassword("");
      onSuccess();
    } catch (error) {
      if (request.current !== controller || controller.signal.aborted) return;
      setMessage(error instanceof Error ? error.message : "로그인하지 못했어요. 다시 시도해 주세요.");
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); }
    }
  }

  return <form className={styles.localLoginForm} onSubmit={submit} aria-labelledby="local-login-heading" aria-busy={busy}>
    <h2 id="local-login-heading">로컬 계정으로 로그인</h2>
    <p>테스트 계정으로 서비스를 둘러보세요.</p>
    <label htmlFor="local-login-email">이메일</label>
    <input id="local-login-email" name="email" type="email" autoComplete="username" required maxLength={254}
      value={email} onChange={event => setEmail(event.target.value)} disabled={disabled || busy} />
    <label htmlFor="local-login-password">비밀번호</label>
    <input id="local-login-password" name="password" type="password" autoComplete="current-password" required minLength={8} maxLength={128}
      value={password} onChange={event => setPassword(event.target.value)} disabled={disabled || busy} aria-describedby="local-login-feedback" />
    <PrimaryButton type="submit" disabled={disabled || busy || !email.trim() || password.length < 8}>
      {busy ? "로그인하고 있어요…" : "로컬 계정 로그인"}
    </PrimaryButton>
    <div id="local-login-feedback" className={styles.loginFeedback} role="alert">{message}</div>
    {message && <button type="button" className={styles.textButton} onClick={onSuccess} disabled={busy}>로그인 상태 다시 확인</button>}
  </form>;
}
