import { Link } from 'react-router-dom'
import { ChevronRight } from 'lucide-react'

/**
 * The single page-header pattern: optional breadcrumbs, title, one-line
 * description, and right-aligned actions. Every top-level page uses this so
 * headings sit on the same baseline across the product.
 *
 * @param {Array<{label: string, to?: string}>} breadcrumbs
 */
export default function PageHeader({
  title,
  subtitle,
  actions,
  breadcrumbs,
  leading,
  className = '',
}) {
  return (
    <header className={`ui-page-header ${className}`}>
      <div className="min-w-0 flex items-start gap-3">
        {leading}
        <div className="min-w-0">
          {breadcrumbs?.length > 0 && (
            <nav className="ui-breadcrumb" aria-label="Breadcrumb">
              {breadcrumbs.map((crumb, i) => (
                <span key={`${crumb.label}-${i}`} className="flex items-center gap-1.5">
                  {i > 0 && <ChevronRight size={11} aria-hidden="true" />}
                  {crumb.to
                    ? <Link to={crumb.to}>{crumb.label}</Link>
                    : <span aria-current="page">{crumb.label}</span>}
                </span>
              ))}
            </nav>
          )}
          <h1 className="ui-page-title truncate">{title}</h1>
          {subtitle && <p className="ui-page-subtitle">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="ui-page-actions">{actions}</div>}
    </header>
  )
}
