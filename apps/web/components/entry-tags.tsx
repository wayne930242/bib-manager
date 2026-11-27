"use client"

import { useState } from "react"
import { Plus, Save, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { normalizeTags, updateEntry, type Entry } from "@/lib/api"
import { clearStoredSession, readStoredSession } from "@/lib/admin-session"
import { cn } from "@/lib/utils"

interface TagListProps {
  tags: string[]
  limit?: number
  className?: string
}

/** Read-only tag chips; with `limit`, the rest collapse into "+N". */
export function TagList({ tags, limit, className }: TagListProps) {
  if (tags.length === 0) return null
  const shown = limit === undefined ? tags : tags.slice(0, limit)
  const hidden = tags.length - shown.length
  return (
    <span className={cn("inline-flex flex-wrap gap-1", className)}>
      {shown.map((tag) => (
        <span
          key={tag}
          className="rounded-full bg-amber-50 px-2 py-0.5 text-xs text-amber-800"
        >
          {tag}
        </span>
      ))}
      {hidden > 0 && (
        <span className="px-1 py-0.5 text-xs text-neutral-400">+{hidden}</span>
      )}
    </span>
  )
}

interface TagEditorProps {
  entry: Entry
  onSaved: (entry: Entry) => void
}

/** Edit an entry's tags one chip at a time; saving needs the management session. */
export function TagEditor({ entry, onSaved }: TagEditorProps) {
  const [tags, setTags] = useState<string[]>(() => entry.tags)
  const [draft, setDraft] = useState("")
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState("")

  const addDraft = () => {
    if (!draft.trim()) return
    setTags((current) => normalizeTags([...current, draft]))
    setDraft("")
  }

  const handleSave = async () => {
    const session = readStoredSession()
    if (!session) {
      setError("Unlock with the management password in the Assets tab to save tags.")
      return
    }
    const next = normalizeTags(draft.trim() ? [...tags, draft] : tags)
    setSaving(true)
    setError("")
    try {
      const saved = await updateEntry(entry.key, { tags: next }, session.token)
      setTags(saved.tags)
      setDraft("")
      onSaved(saved)
    } catch (caught) {
      if (caught instanceof Error && caught.message === "PRIVATE_SESSION_EXPIRED") {
        clearStoredSession()
        setError("Session expired. Unlock again in the Assets tab.")
      } else {
        setError("Failed to save tags. Tags may not contain braces or backslashes.")
        console.error("Failed to save tags:", caught)
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">
        {tags.length === 0 && <span className="text-sm text-neutral-400">No tags</span>}
        {tags.map((tag) => (
          <span
            key={tag}
            className="inline-flex items-center gap-1 rounded-full bg-amber-50 py-0.5 pl-2 pr-1 text-xs text-amber-800"
          >
            {tag}
            <button
              type="button"
              aria-label={`Remove tag ${tag}`}
              className="rounded-full p-0.5 hover:bg-amber-100"
              onClick={() => setTags((current) => current.filter((item) => item !== tag))}
            >
              <X className="h-3 w-3" />
            </button>
          </span>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) {
              event.preventDefault()
              addDraft()
            }
          }}
          placeholder="Add a tag, e.g. 形上學"
          className="h-8 text-sm"
        />
        <Button variant="outline" size="sm" onClick={addDraft} disabled={!draft.trim()}>
          <Plus className="h-4 w-4" />
        </Button>
        <Button size="sm" onClick={handleSave} disabled={saving}>
          <Save className="h-4 w-4" />
          {saving ? "Saving…" : "Save tags"}
        </Button>
      </div>
      {error && <p className="text-sm text-red-600">{error}</p>}
    </div>
  )
}
