import { useTheme } from '../../context/ThemeContext'
import logoOnDark from '../../assets/brand/virtual-galaxy-on-dark.png'
import logoOnLight from '../../assets/brand/virtual-galaxy-on-light.png'
import productMark from '../../assets/brand/netorbit-mark.png'
import wordmarkOnDark from '../../assets/brand/netorbit-wordmark-on-dark.png'
import wordmarkOnLight from '../../assets/brand/netorbit-wordmark-on-light.png'

export const PRODUCT_NAME = 'NetOrbit'
export const COMPANY_NAME = 'Virtual Galaxy Infotech Limited'

/** The NetOrbit symbol. It is orange on both themes. Decorative by default. */
export function ProductMark({ height, alt = '', className }) {
  return (
    <img
      src={productMark}
      alt={alt}
      height={height}
      className={className}
      style={{ height, width: 'auto' }}
      draggable={false}
    />
  )
}

/** The NetOrbit name, in the variant that reads on the current theme. */
export function ProductWordmark({ height, alt = PRODUCT_NAME, className, forceTheme }) {
  const { theme } = useTheme()
  return (
    <img
      src={(forceTheme || theme) === 'light' ? wordmarkOnLight : wordmarkOnDark}
      alt={alt}
      height={height}
      className={className}
      style={{ height, width: 'auto' }}
      draggable={false}
    />
  )
}

/**
 * The company's logo, in the variant that reads on the current theme. The two
 * differ only in "virtual": white on dark, dark grey on light, as on the
 * company's own banner and letterhead.
 *
 * Pass an empty `alt` when the company name is already written beside it.
 * `forceTheme` is for surfaces that stay one colour, such as the sign-in scene.
 */
export function BrandLogo({ height, alt = 'Virtual Galaxy', className, forceTheme }) {
  const { theme } = useTheme()
  return (
    <img
      src={(forceTheme || theme) === 'light' ? logoOnLight : logoOnDark}
      alt={alt}
      height={height}
      className={className}
      style={{ height, width: 'auto' }}
      draggable={false}
    />
  )
}

/**
 * Company sign-off, centred along the bottom of the screen.
 *
 * `shell` sits inside the app layout and carries the logo. There the sidebar
 * leaves less width, so the written name drops away on narrow screens and the
 * logo alone carries it. `page` is for screens that already show the logo
 * larger, such as login, so it writes the full name without repeating the mark.
 */
export default function BrandFooter({ variant = 'page' }) {
  return (
    <footer className={`brand-footer brand-footer--${variant}`}>
      {variant === 'shell' && (
        <>
          <BrandLogo height={22} alt="" className="brand-footer-logo" />
          <span className="brand-footer-rule" aria-hidden="true" />
        </>
      )}
      <span className="brand-footer-name">{COMPANY_NAME}</span>
    </footer>
  )
}
