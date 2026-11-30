import type { ContentImageSource } from "@/lib/api";
import styles from "./publication-sources.module.css";

type SourceLink = { url: string; title?: string | null; publisher?: string | null };

export function PublicationSources({ sources = [], imageSources = [], sourceUrl, publisher }: {
  sources?: readonly SourceLink[];
  imageSources?: readonly ContentImageSource[];
  sourceUrl?: string;
  publisher?: string;
}) {
  const articles = sources.length || !sourceUrl ? sources : [{ url: sourceUrl, title: "원문 출처", publisher }];
  if (!articles.length && !imageSources.length) return null;
  return <section className={styles.sources} aria-label="콘텐츠 출처">
    <h2>출처</h2>
    {articles.length > 0 && <ul>{articles.map(source =>
      <li key={source.url}><a href={source.url} target="_blank" rel="noopener noreferrer">
        {source.title || source.publisher || new URL(source.url).hostname}
      </a>{source.publisher && source.title && source.title !== source.publisher ? <span>{source.publisher}</span> : null}</li>
    )}</ul>}
    {imageSources.length > 0 && <details className={styles.imageSources}>
      <summary>이미지 출처 {imageSources.length}건</summary>
      <ul>{imageSources.map(source =>
        <li key={JSON.stringify([source.sourceUrl, source.originalUrl])}>
          <a href={source.sourceUrl} target="_blank" rel="noopener noreferrer">{source.label}</a>
          {source.originalUrl && <a className={styles.original} href={source.originalUrl} target="_blank" rel="noopener noreferrer"
            aria-label={`${source.label} 원본 이미지`}>원본 이미지</a>}
        </li>
      )}</ul>
    </details>}
  </section>;
}
