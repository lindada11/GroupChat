import { isValidElement, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Icon } from "./Icon";

function highlightMentions(children: ReactNode) {
  const parts = Array.isArray(children) ? children : [children];
  return parts.flatMap((part, index) => typeof part === "string"
    ? part.split(/(@[A-Za-z0-9][A-Za-z0-9_-]*)/g).map((text, match) => match % 2 === 1
      ? <span key={`${index}-${match}`} className="msg-mention">{text}</span>
      : text)
    : [part]);
}

function CodeBlock({ children }: { children: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const code = isValidElement<{ className?: string; children?: ReactNode }>(children) ? children.props : null;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(String(code?.children || ""));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };
  return <figure className="msg-block">
    <figcaption>
      <span>{code?.className?.replace(/^language-/, "") || "代码"}</span>
      <button type="button" onClick={() => void copy()} aria-label="复制代码">
        {copied ? <><Icon name="check" size={12} /> 已复制</> : "复制"}
      </button>
    </figcaption>
    <pre>{children}</pre>
  </figure>;
}

export function MessageContent({ text }: { text: string }) {
  return <div className="message-markdown">
    <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={{
      a: ({ href, children }) => href && /^https?:\/\//i.test(href)
        ? <a className="msg-link" href={href} target="_blank" rel="noopener noreferrer">{children}</a>
        : <>{children}</>,
      img: ({ alt }) => <span>{alt}</span>,
      p: ({ children }) => <p>{highlightMentions(children)}</p>,
      li: ({ children }) => <li>{highlightMentions(children)}</li>,
      pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
      table: ({ children }) => <div className="message-table-scroll"><table>{children}</table></div>,
    }}>{text}</ReactMarkdown>
  </div>;
}
