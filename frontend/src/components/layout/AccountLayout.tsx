import { Link, Navigate, Outlet, useNavigate } from 'react-router'
import { authApi } from '@/api/auth'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useAuthStore } from '@/stores/authStore'

export function AccountLayout() {
  const navigate = useNavigate()
  const { user, logout } = useAuthStore()

  if (!user) {
    return <Navigate to="/login" replace />
  }

  const handleLogout = async () => {
    try {
      await authApi.logout()
    } finally {
      logout()
      navigate('/login')
    }
  }

  return (
    <div className="min-h-screen bg-background flex flex-col">
      <header className="sticky top-0 z-50 border-b bg-background/95 backdrop-blur">
        <div className="container mx-auto flex h-14 items-center gap-3 px-4">
          <Link to="/copy-trading" className="flex items-center gap-2 font-semibold">
            <img src="/logo.png" alt="OpenAlgo" className="h-8 w-8" />
            <span>OpenAlgo Copy Trading</span>
          </Link>
          <Badge variant="secondary">Paper only</Badge>
          <div className="ml-auto flex items-center gap-2">
            {!user.broker && (
              <Button variant="ghost" size="sm" asChild>
                <Link to="/broker">Broker setup</Link>
              </Button>
            )}
            <span className="hidden text-sm text-muted-foreground sm:inline">{user.username}</span>
            <Button variant="outline" size="sm" onClick={() => void handleLogout()}>
              Log out
            </Button>
          </div>
        </div>
      </header>
      <main className="container mx-auto flex-1 px-4 py-6">
        <Outlet />
      </main>
    </div>
  )
}
