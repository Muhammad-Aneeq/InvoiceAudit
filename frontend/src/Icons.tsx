/** Tiny inline icon set — stroke-based, inherits currentColor. */

type P = { size?: number; className?: string }

function base(props: P) {
  return {
    width: props.size ?? 18,
    height: props.size ?? 18,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.8,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    className: props.className,
    'aria-hidden': true,
  }
}

export function IconShield(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M12 3l7 3v5c0 4.6-3 8.4-7 10-4-1.6-7-5.4-7-10V6l7-3z" />
      <path d="M9 12l2 2 4-4.5" />
    </svg>
  )
}

export function IconList(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M8 6h13M8 12h13M8 18h13" />
      <circle cx="4" cy="6" r="1" fill="currentColor" stroke="none" />
      <circle cx="4" cy="12" r="1" fill="currentColor" stroke="none" />
      <circle cx="4" cy="18" r="1" fill="currentColor" stroke="none" />
    </svg>
  )
}

export function IconUpload(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M12 16V4m0 0l-4.5 4.5M12 4l4.5 4.5" />
      <path d="M4 15v3.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V15" />
    </svg>
  )
}

export function IconCloud(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M7 18a4.5 4.5 0 1 1 .9-8.9A6 6 0 0 1 19.5 11 3.5 3.5 0 0 1 18 18H7z" />
      <path d="M12 15v-4m0 0l-2 2m2-2l2 2" />
    </svg>
  )
}

export function IconCheck(props: P) {
  return (
    <svg {...base(props)}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 12.5l2.3 2.3 4.7-5.3" />
    </svg>
  )
}

export function IconAlert(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M12 4L2.8 19.5h18.4L12 4z" />
      <path d="M12 10v4.2" />
      <circle cx="12" cy="17" r="0.6" fill="currentColor" stroke="none" />
    </svg>
  )
}

export function IconClock(props: P) {
  return (
    <svg {...base(props)}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3.2 1.8" />
    </svg>
  )
}

export function IconTrash(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M4.5 6.5h15M9.5 6V4.5A1.5 1.5 0 0 1 11 3h2a1.5 1.5 0 0 1 1.5 1.5V6" />
      <path d="M6.5 6.5l.8 12A2 2 0 0 0 9.3 20.5h5.4a2 2 0 0 0 2-1.9l.8-12.1" />
      <path d="M10 10.5v6M14 10.5v6" />
    </svg>
  )
}

export function IconDoc(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M6 3.5h8L19 8.5v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-16a1 1 0 0 1 1-1z" />
      <path d="M14 3.5V9h5" />
      <path d="M8.5 13h7M8.5 16.5h7" />
    </svg>
  )
}

export function IconZap(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M13 2.5L4.5 13.5H11l-1 8 8.5-11H12l1-8z" />
    </svg>
  )
}

export function IconCoin(props: P) {
  return (
    <svg {...base(props)}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5v9M9.5 9.8c0-1 1.1-1.8 2.5-1.8s2.5.8 2.5 1.8-1.1 1.7-2.5 1.9-2.5.9-2.5 1.9 1.1 1.8 2.5 1.8 2.5-.8 2.5-1.8" />
    </svg>
  )
}

export function IconCrop(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M7 3v14a1 1 0 0 0 1 1h13" />
      <path d="M3 7h14a1 1 0 0 1 1 1v13" />
    </svg>
  )
}

export function IconArrowLeft(props: P) {
  return (
    <svg {...base(props)}>
      <path d="M19 12H5m0 0l6-6m-6 6l6 6" />
    </svg>
  )
}
