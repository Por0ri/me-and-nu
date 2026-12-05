import { mockMagazines } from "./magazine-mock";
import type { HomeDetailTarget } from "./home";
import type { DemoBookmarkControls, SavedDataSource } from "./saved";

export type DemoSavedSource = SavedDataSource & DemoBookmarkControls & { reset(): void };

// Explicit local asset provenance: docs/asset-provenance/pivot/saved/sources.json. This is not
// a URL-pattern heuristic; service images never inherit this Demo-only flag.
const verifiedEmbeddedCovers = new Set(["/pivot/home/slide-1.png", "/pivot/home/slide-5.png"]);

// One store per DemoFlow mount. No module-global user state or browser storage.
export function createDemoSavedSource(): DemoSavedSource {
  const initial = mockMagazines.map((article) => article.contentId);
  let ids = [...initial]; let revision = 0;
  const listeners = new Set<() => void>();
  const matches = (target: HomeDetailTarget) => mockMagazines.find((article) => article.postId === target.postId && article.contentId === target.contentId);
  function publish() { revision++; listeners.forEach((listener) => listener()); }
  return {
    kind: "demo",
    async load() {
      return { status: "ready", saved: { origin: "demo", cards: ids.flatMap((id) => {
        const article = mockMagazines.find((item) => item.contentId === id);
        return article ? [structuredClone({ postId: article.postId, contentId: article.contentId, title: article.title, image: article.image,
          ...(article.image && verifiedEmbeddedCovers.has(article.image.src) ? { imageHasEmbeddedCopy: true as const } : {}) })] : [];
      }) } };
    },
    has(target) { return !!matches(target) && ids.includes(target.contentId); },
    toggle(target) {
      if (!matches(target)) return;
      ids = ids.includes(target.contentId) ? ids.filter((id) => id !== target.contentId) : [...ids, target.contentId];
      publish();
    },
    subscribe(listener) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    getSnapshot() { return revision; },
    reset() { ids = [...initial]; publish(); },
  };
}
