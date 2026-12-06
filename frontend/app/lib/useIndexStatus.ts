import { useEffect, useState } from "react"
import { api } from "@/api/client"
import type { IndexStatus } from "@/api/types"

export function useIndexStatus() {
  const [status, setStatus] = useState<IndexStatus | null>(null)

  useEffect(() => {
    let active = true
    const refresh = () => api.indexStatus().then((next) => active && setStatus(next)).catch(() => undefined)
    refresh()
    const timer = window.setInterval(refresh, 1000)
    return () => { active = false; window.clearInterval(timer) }
  }, [])

  return status
}
