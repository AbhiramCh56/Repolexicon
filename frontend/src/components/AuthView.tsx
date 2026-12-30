import { useState } from "react"
import { ArrowLeftIcon, FolderGit2Icon, Loader2Icon } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { startOAuth, type AuthMode } from "@/lib/oauth"

function GoogleIcon() {
  return (
    <svg viewBox="0 0 24 24" className="size-4" aria-hidden>
      <path fill="#4285F4" d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58v3h3.86c2.26-2.09 3.56-5.17 3.56-8.82z" />
      <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.86-3c-1.08.72-2.45 1.16-4.07 1.16-3.13 0-5.78-2.11-6.73-4.96H1.29v3.09C3.26 21.3 7.31 24 12 24z" />
      <path fill="#FBBC05" d="M5.27 14.29c-.25-.72-.38-1.49-.38-2.29s.14-1.57.38-2.29V6.62H1.29C.47 8.24 0 10.06 0 12s.47 3.76 1.29 5.38l3.98-3.09z" />
      <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.7 1.29 6.62l3.98 3.09C6.22 6.86 8.87 4.75 12 4.75z" />
    </svg>
  )
}

function GitHubIcon() {
  return (
    <svg viewBox="0 0 24 24" className="size-4 fill-current" aria-hidden>
      <path d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.58.11.79-.25.79-.55v-2.16c-3.2.7-3.88-1.36-3.88-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.19 1.77 1.19 1.03 1.77 2.7 1.26 3.36.96.1-.75.4-1.26.73-1.55-2.55-.29-5.24-1.28-5.24-5.68 0-1.26.45-2.28 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.18 1.18a11.1 11.1 0 0 1 5.8 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.76.11 3.05.74.81 1.19 1.83 1.19 3.09 0 4.41-2.69 5.38-5.26 5.67.41.36.78 1.06.78 2.14v3.17c0 .3.21.67.8.55A11.51 11.51 0 0 0 23.5 12C23.5 5.65 18.35.5 12 .5z" />
    </svg>
  )
}

type AuthViewProps = {
  mode: AuthMode
  onModeChange: (mode: AuthMode) => void
  email: string
  setEmail: (value: string) => void
  password: string
  setPassword: (value: string) => void
  onSubmit: () => void
  submitting: boolean
  message: string
  oauthProviders: string[]
  onBack?: () => void
}

export default function AuthView({
  mode,
  onModeChange,
  email,
  setEmail,
  password,
  setPassword,
  onSubmit,
  submitting,
  message,
  oauthProviders,
  onBack,
}: AuthViewProps) {
  const isLogin = mode === "login"
  const [includePrivate, setIncludePrivate] = useState(false)
  const hasGoogle = oauthProviders.includes("google")
  const hasGitHub = oauthProviders.includes("github")
  const hasOAuth = hasGoogle || hasGitHub

  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-hidden bg-background p-4">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-gradient-to-b from-primary/10 via-transparent to-transparent"
      />
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[linear-gradient(to_right,rgba(127,127,127,0.12)_1px,transparent_1px),linear-gradient(to_bottom,rgba(127,127,127,0.12)_1px,transparent_1px)] bg-[size:36px_36px] [mask-image:radial-gradient(ellipse_at_center,black,transparent_72%)]"
      />

      <div className="relative z-10 w-full max-w-md">
        {onBack && (
          <button
            type="button"
            onClick={onBack}
            className="mb-4 inline-flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground"
          >
            <ArrowLeftIcon className="size-4" />
            Back to home
          </button>
        )}

        <Card className="w-full">
          <CardHeader className="items-center text-center">
            <div className="mb-2 flex size-11 items-center justify-center rounded-xl bg-primary text-primary-foreground">
              <FolderGit2Icon className="size-6" />
            </div>
            <CardTitle className="text-2xl">
              {isLogin ? "Sign in to RepoLexicon" : "Create your account"}
            </CardTitle>
            <CardDescription>
              {isLogin
                ? "Welcome back — sign in to your workspace"
                : "Start mapping your repositories in seconds"}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {message && (
              <Alert variant="destructive">
                <AlertDescription>{message}</AlertDescription>
              </Alert>
            )}

            {hasOAuth && (
              <div className="space-y-2.5">
                {hasGoogle && (
                  <Button
                    type="button"
                    variant="outline"
                    className="h-10 w-full"
                    disabled={submitting}
                    onClick={() => startOAuth("google")}
                  >
                    <GoogleIcon />
                    {isLogin ? "Continue with Google" : "Sign up with Google"}
                  </Button>
                )}
                {hasGitHub && (
                  <>
                    <Button
                      type="button"
                      variant="outline"
                      className="h-10 w-full"
                      disabled={submitting}
                      onClick={() => startOAuth("github", includePrivate)}
                    >
                      <GitHubIcon />
                      {isLogin ? "Continue with GitHub" : "Sign up with GitHub"}
                    </Button>
                    <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                      <input
                        type="checkbox"
                        checked={includePrivate}
                        onChange={(e) => setIncludePrivate(e.target.checked)}
                        className="size-3.5 accent-primary"
                      />
                      Include access to my private GitHub repositories
                    </label>
                  </>
                )}
              </div>
            )}

            {hasOAuth && (
              <div className="flex items-center gap-3 text-xs text-muted-foreground">
                <span className="h-px flex-1 bg-border" />
                or
                <span className="h-px flex-1 bg-border" />
              </div>
            )}

            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault()
                if (!submitting) onSubmit()
              }}
            >
              <div className="space-y-2">
                <Label htmlFor="email">Email</Label>
                <Input
                  id="email"
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="developer@example.com"
                  className="h-9"
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="password">Password</Label>
                <Input
                  id="password"
                  type="password"
                  required
                  minLength={8}
                  maxLength={72}
                  autoComplete={isLogin ? "current-password" : "new-password"}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  className="h-9"
                />
                {!isLogin && (
                  <p className="text-xs text-muted-foreground">
                    8–72 characters
                  </p>
                )}
              </div>

              <Button type="submit" className="h-9 w-full" disabled={submitting}>
                {submitting && (
                  <Loader2Icon className="size-4 animate-spin motion-reduce:animate-none" />
                )}
                {isLogin ? "Sign in" : "Create account"}
              </Button>
            </form>

            <p className="text-center text-sm text-muted-foreground">
              {isLogin ? "Don't have an account? " : "Already have an account? "}
              <button
                type="button"
                className="font-medium text-foreground underline-offset-4 hover:underline"
                onClick={() => onModeChange(isLogin ? "register" : "login")}
              >
                {isLogin ? "Sign up" : "Sign in"}
              </button>
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
