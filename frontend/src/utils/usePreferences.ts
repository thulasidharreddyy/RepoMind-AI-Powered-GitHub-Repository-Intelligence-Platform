import { useLayoutEffect, useState } from 'react'

function read(key: string) {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export function usePreferences() {
  const [dark, setDark] = useState(() => read('repomind.theme') !== 'light')
  const [reduce, setReduce] = useState(() => read('repomind.motion') === 'reduce')
  useLayoutEffect(() => {
    const root = document.documentElement
    root.classList.toggle('dark', dark)
    root.dataset.motion = reduce ? 'reduce' : 'system'
    try {
      localStorage.setItem('repomind.theme', dark ? 'dark' : 'light')
      localStorage.setItem('repomind.motion', root.dataset.motion)
    } catch {
      /* Unavailable storage leaves preferences in memory. */
    }
  }, [dark, reduce])
  return { dark, setDark, reduce, setReduce }
}
