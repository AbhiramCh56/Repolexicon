import axios from "axios"
import { toast } from "sonner"

import api from "../api/axiosConfig"

export type AuthMode = "login" | "register"

/** Start Google/GitHub OAuth in the browser; api attaches Bearer token when logged in. */
export async function startOAuth(
  provider: "google" | "github",
  privateRepos = false,
) {
  try {
    const res = await api.get<{ authorization_url: string }>(
      `/auth/${provider}/start`,
      { params: { private_repos: privateRepos } },
    )
    window.location.href = res.data.authorization_url
  } catch (err: unknown) {
    const detail = axios.isAxiosError<{ detail?: string }>(err)
      ? err.response?.data?.detail || err.message
      : "Could not start sign-in"
    toast.error(detail)
  }
}
