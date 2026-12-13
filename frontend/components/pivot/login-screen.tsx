"use client";

import { useEffect, useRef, useState } from "react";
import { isRestorationSession, oauthErrorMessage, startSnsLogin, type SnsProvider } from "@/lib/pivot/services";
import { canUseLocalPasswordLogin } from "@/lib/pivot/local-login";
import { usePivotSession } from "./pivot-session";
import { LocalPasswordLogin } from "./local-password-login";
import { AccountRestorationScreen } from "./account-restoration-screen";
import { PivotAsset, PivotBrand, PivotFrame, PrimaryButton } from "./pivot-ui";
import styles from "./pivot.module.css";

export function LoginScreen({ preview = false, onDemoContinue }: { preview?: boolean; onDemoContinue?: () => void }) {
  const demo = onDemoContinue !== undefined;
  const { state, refresh, restoreAccount, returnToLogin } = usePivotSession();
  const [message, setMessage] = useState("");
  const [localLogin, setLocalLogin] = useState(false);
  const [pendingProvider, setPendingProvider] = useState<SnsProvider | null>(null);
  const loginPending = useRef(false);
  const loginRequest = useRef<AbortController | null>(null);
  const checkingSession = !preview && !demo && state.status === "loading";
  useEffect(() => { setLocalLogin(!preview && !demo && canUseLocalPasswordLogin()); }, [preview, demo]);
  useEffect(() => {
    if (!preview && !demo) setMessage(oauthErrorMessage(new URLSearchParams(window.location.search).get("error")));
  }, [preview, demo]);
  useEffect(() => {
    if (preview || demo) return;
    const reset = () => {
      loginRequest.current?.abort(); loginRequest.current = null;
      loginPending.current = false;
      setPendingProvider(null);
    };
    reset();
    const restoreLoginControls = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      reset();
    };
    // The provider may be left with Back instead of completing its callback.
    window.addEventListener("pageshow", restoreLoginControls);
    return () => { loginRequest.current?.abort(); loginRequest.current = null; window.removeEventListener("pageshow", restoreLoginControls); };
  }, [preview, demo, state.session?.csrfToken, checkingSession]);
  async function login(provider: SnsProvider) {
    if (preview || demo) {
      setMessage(`${provider === "kakao" ? "카카오" : "네이버"} 로그인 UI를 확인했어요. 실제 로그인은 진행되지 않아요.${demo ? " 아래 시연용 버튼으로 계속해 주세요." : ""}`);
      return;
    }
    if (checkingSession || loginPending.current) return;
    loginPending.current = true;
    const controller = new AbortController();
    loginRequest.current = controller;
    setPendingProvider(provider);
    setMessage("");
    try { await startSnsLogin(provider, { signal: controller.signal }); }
    catch (error) {
      if (loginRequest.current !== controller || controller.signal.aborted) return;
      loginRequest.current = null;
      loginPending.current = false;
      setPendingProvider(null);
      setMessage(error instanceof Error ? error.message : "로그인을 시작할 수 없어요.");
    }
  }
  if (!preview && !demo && isRestorationSession(state.session) && restoreAccount && returnToLogin) {
    return <AccountRestorationScreen key={state.session?.csrfToken} scheduledDeleteAt={state.session?.scheduledDeleteAt} restore={restoreAccount} returnToLogin={returnToLogin} />;
  }
  const sessionNotice = !preview && !demo && state.session?.sessionState === "active"
    ? "로그인을 확인했어요. 홈으로 이동하고 있어요."
    : !preview && !demo && (!localLogin || state.status === "error") ? state.message : "";
  return <PivotFrame chrome={preview}>
    <section className={`${styles.loginIntro} ${localLogin ? styles.localLoginIntro : ""}`} aria-labelledby="login-heading">
      <PivotBrand screen="login" />
      <h1 id="login-heading" tabIndex={-1}>당신의 취향에<br />딱 맞는 정보를 만나보세요</h1>
      <div className={styles.loginMascot}><PivotAsset screen="login" name="imgImage36" width={169} height={205.183} /></div>
    </section>
    <div className={styles.loginActions}>
      {localLogin ? <LocalPasswordLogin disabled={checkingSession} onSuccess={refresh} /> : <>
      <div className={styles.bubble} aria-hidden="true"><span>SNS로 간편하게 시작하기</span><PivotAsset screen="login" name="imgPolygon3" width={10.392} height={6} /></div>
      <button type="button" className={styles.kakao} onClick={() => login("kakao")} disabled={checkingSession || pendingProvider !== null} aria-busy={pendingProvider === "kakao"} aria-describedby="login-feedback">
        <span className={styles.kakaoBackground} aria-hidden="true"><PivotAsset screen="login" name="imgRoundedRectangle2" width={327} height={40} /></span>
        <span className={styles.providerLabel}><PivotAsset screen="login" name="imgShape1" width={18} height={16.889} />카카오 로그인</span>
      </button>
      <button type="button" className={styles.naver} onClick={() => login("naver")} disabled={checkingSession || pendingProvider !== null} aria-busy={pendingProvider === "naver"} aria-describedby="login-feedback">
        <span className={styles.naverCrop}><PivotAsset screen="login" name="img2" /></span>네이버 로그인
      </button>
      </>}
      <div id="login-feedback" className={styles.loginFeedback} role="status" aria-live="polite">{pendingProvider ? "로그인 화면으로 이동하고 있어요." : checkingSession ? "로그인 상태를 확인하고 있어요." : message || sessionNotice}</div>
      {onDemoContinue && <div className={styles.demoEntry}>
        <p id="demo-entry-notice">SNS 버튼으로 실제 로그인하지 않습니다.<br />로그인 없이 화면 흐름을 시연할 수 있어요.</p>
        <PrimaryButton onClick={onDemoContinue} aria-describedby="demo-entry-notice">로그인 없이 시연 계속하기</PrimaryButton>
      </div>}
      {!preview && !demo && state.status === "error" && <button className={styles.textButton} type="button" onClick={refresh}>로그인 상태 다시 확인</button>}
    </div>
  </PivotFrame>;
}
