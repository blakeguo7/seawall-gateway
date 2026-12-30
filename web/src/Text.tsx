import { type ComponentProps, memo, useRef, useState } from 'react'
import { Check, Copy } from 'lucide-react'
import Markdown from 'react-markdown'
import rehypeHighlight from 'rehype-highlight'
import remarkGfm from 'remark-gfm'

/** A button that copies, and shows for a moment that it did. */
export function CopyButton({ text, label = '复制' }: { text: () => string; label?: string }) {
  const [done, setDone] = useState(false)
  const copy = () => {
    void navigator.clipboard.writeText(text()).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) })
  }
  return <button type="button" className="icon" aria-label={label} title={label} onClick={copy}>{done ? <Check size={15} /> : <Copy size={15} />}</button>
}

function Code({ children }: ComponentProps<'pre'>) {
  const box = useRef<HTMLPreElement>(null)
  const inner = (children as { props?: { className?: string } } | undefined)?.props?.className ?? ''
  const language = /language-([\w+#.-]+)/.exec(inner)?.[1] ?? ''
  return (
    <div className="code">
      <header><span>{language}</span><CopyButton text={() => box.current?.textContent ?? ''} /></header>
      <pre ref={box}>{children}</pre>
    </div>
  )
}

/**
 * What the agent writes, as Markdown. HTML in it is shown as text, and pictures become links: loading a
 * picture from another server would tell that server whatever the agent was talked into putting in its address.
 */
export const Text = memo(({ children }: { children: string }) => (
  <Markdown
    remarkPlugins={[remarkGfm]}
    rehypePlugins={[[rehypeHighlight, { detect: false }]]}
    components={{
      a: ({ href, children: label }) => <a href={href} target="_blank" rel="noreferrer noopener">{label}</a>,
      img: ({ src, alt }) => <a href={typeof src === 'string' ? src : undefined} target="_blank" rel="noreferrer noopener">{alt || '图片'}</a>,
      pre: Code,
      table: ({ children: rows }) => <div className="scroll-x"><table>{rows}</table></div>,
    }}
  >
    {children}
  </Markdown>
))
