import { Link } from 'react-router'

export function NotFoundPage() {
  return (
    <div className="space-y-2">
      <h1 className="text-xl font-semibold tracking-tight">Page not found</h1>
      <Link to="/" className="text-sm underline">
        Back to overview
      </Link>
    </div>
  )
}
