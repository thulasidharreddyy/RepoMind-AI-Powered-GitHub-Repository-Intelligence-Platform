import { memo } from 'react'
export function Logo() {
  return (
    <svg width="32" height="32" viewBox="0 0 32 32" fill="currentColor" aria-hidden>
      <path d="M1 9 16 1l15 8-15 8zM1 16l5-2.7 10 5.4 10-5.4 5 2.7-15 8zM1 23l5-2.7 10 5.4 10-5.4 5 2.7-15 8z" />
    </svg>
  )
}
// Sample a projected height field back to front, hiding the far slopes.
export const Terrain = memo(function Terrain() {
  const hill = (x: number, z: number, a: number, b: number, w: number, h: number) =>
    h * Math.exp(-(((x - a + z * 1.3) / w) ** 2 + ((z - b) / 14) ** 2))
  function point(i: number, z: number) {
    const x = i * 6
    const y =
      160 +
      z * 2.1 -
      hill(x, z, 490, 16, 91, 159) -
      hill(x, z, 310, 25, 83, 92) -
      hill(x, z, 644, 33, 95, 122) -
      hill(x, z, 452, 46, 90, 78) -
      hill(x, z, 220, 46, 86, 61) +
      9 * Math.sin(x * 0.04 + z * 0.13) +
      4 * Math.cos(x * 0.093 - z * 0.14) +
      2 * Math.sin(x * 0.166 + z * 0.25)
    return x + ',' + y.toFixed(1)
  }
  return (
    <svg className="terrain" viewBox="0 0 720 260" preserveAspectRatio="none" aria-hidden>
      {Array.from({ length: 50 }, (_, z) => {
        const row = Array.from({ length: 121 }, (_, i) => point(i, z))
        return (
          <g key={z} stroke="currentColor" strokeWidth=".85" strokeOpacity={0.94 - z * 0.012}>
            <path fill="var(--field)" d={'M' + row.join(' ') + 'V310H0Z'} />
            <path
              strokeOpacity=".45"
              d={row.map((p, i) => 'M' + p + 'L' + point(i, z + 1)).join('')}
            />
          </g>
        )
      })}
      {[
        [470, 36],
        [272, 118],
        [597, 104],
      ].map(([x, y]) => (
        <g key={x} fill="currentColor">
          <path d={`M${x} 0V${y}`} stroke="currentColor" strokeDasharray="3 5" />
          <circle cx={x} cy={y} r="10" opacity=".2" />
          <circle cx={x} cy={y} r="4" />
        </g>
      ))}
    </svg>
  )
})
