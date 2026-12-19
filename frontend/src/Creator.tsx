import { useRef } from 'react'
import { motion, useReducedMotion } from 'motion/react'
import { CircleHelp, X } from 'lucide-react'
export function Creator() {
  const reduced = useReducedMotion() || document.documentElement.dataset.motion === 'reduce'
  return (
    <section className="creator-signature" aria-label="The human behind RepoMind">
      <div className="creator-portrait">
        {[0, 1].map((i) => (
          <motion.span
            key={i}
            className={'creator-orbit orbit-' + i}
            aria-hidden
            initial={false}
            whileInView={
              typeof IntersectionObserver === 'undefined'
                ? undefined
                : { rotate: reduced ? 0 : 120 + i * 40 }
            }
            viewport={{ once: true }}
            transition={{ duration: reduced ? 0 : 3 + i, ease: 'easeOut' }}
          >
            <i />
            <i />
          </motion.span>
        ))}
        <motion.img
          whileHover={reduced ? undefined : { scale: 1.025 }}
          src="/thulasidhar-reddy.jpg"
          alt="Thulasidhar Reddy"
          width={144}
          height={144}
          loading="lazy"
          decoding="async"
        />
      </div>
      <div>
        <small>THE HUMAN BEHIND REPOMIND</small>
        <p>Designed &amp; Developed by</p>
        <h2>Thulasidhar Reddy</h2>
        <p>Building intelligent tools for developers.</p>
        <blockquote>“An idea, a lot of curiosity, and countless lines of code.”</blockquote>
      </div>
    </section>
  )
}
export function Footer() {
  const dialog = useRef<HTMLDialogElement>(null)
  return (
    <>
      <footer className="global-footer">
        <button onClick={() => dialog.current?.showModal()}>
          <CircleHelp size={16} />
          About RepoMind
        </button>
        <span>Created by Thulasidhar Reddy</span>
      </footer>
      <dialog
        ref={dialog}
        className="about-repomind"
        aria-label="About RepoMind"
        onClick={(e) => {
          if (e.target === dialog.current) dialog.current.close()
        }}
      >
        <button
          className="close-about"
          aria-label="Close About"
          onClick={() => dialog.current?.close()}
        >
          <X />
        </button>
        <h2>RepoMind</h2>
        <p>Explore repositories, ask grounded questions and inspect the source behind an answer.</p>
        <Creator />
      </dialog>
    </>
  )
}
