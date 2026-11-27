"use client"

import { useState, useEffect, useCallback } from "react"
import { Search, LayoutGrid, List, Download, Check } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { EntryTable } from "@/components/entry-table"
import { EntryCard } from "@/components/entry-card"
import { EntryDialog } from "@/components/entry-dialog"
import {
  getEntries,
  getTagCounts,
  searchEntries,
  exportBibliography,
  getCiteFormat,
  type Entry,
  type TagCount,
} from "@/lib/api"
import { clearStoredSession, readStoredSession } from "@/lib/admin-session"

function useDebounce<T>(value: T, delay: number): T {
  const [debouncedValue, setDebouncedValue] = useState(value)
  useEffect(() => {
    const handler = setTimeout(() => setDebouncedValue(value), delay)
    return () => clearTimeout(handler)
  }, [value, delay])
  return debouncedValue
}

export default function Home() {
  const [entries, setEntries] = useState<Entry[]>([])
  const [loading, setLoading] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState("")
  const [query, setQuery] = useState("")
  const [view, setView] = useState<"table" | "card">("table")
  const [selectedEntry, setSelectedEntry] = useState<Entry | null>(null)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [total, setTotal] = useState(0)
  const [tagCounts, setTagCounts] = useState<TagCount[]>([])
  const [selectedTag, setSelectedTag] = useState<string | null>(null)
  const [showAllTags, setShowAllTags] = useState(false)

  const debouncedQuery = useDebounce(query, 300)

  const loadEntries = useCallback(async () => {
    try {
      if (debouncedQuery.trim()) {
        const result = await searchEntries(debouncedQuery)
        const wanted = selectedTag?.toLocaleLowerCase()
        const matching = wanted
          ? result.entries.filter((entry) =>
              entry.tags.some((tag) => tag.toLocaleLowerCase() === wanted)
            )
          : result.entries
        setEntries(matching)
        setTotal(matching.length)
      } else {
        const result = await getEntries(1, 100, selectedTag ? [selectedTag] : [])
        setEntries(result.entries)
        setTotal(result.total)
      }
    } catch (error) {
      console.error("Failed to load entries:", error)
    } finally {
      setLoading(false)
    }
  }, [debouncedQuery, selectedTag])

  const loadTagCounts = useCallback(async () => {
    try {
      setTagCounts(await getTagCounts())
    } catch (error) {
      console.error("Failed to load tags:", error)
    }
  }, [])

  useEffect(() => {
    loadEntries()
  }, [loadEntries])

  useEffect(() => {
    loadTagCounts()
  }, [loadTagCounts])

  const handleSaved = (saved: Entry) => {
    setEntries((current) =>
      current.map((entry) => (entry.key === saved.key ? { ...entry, ...saved } : entry))
    )
    setSelectedEntry(saved)
    loadTagCounts()
  }

  const visibleTags = showAllTags ? tagCounts : tagCounts.slice(0, 16)

  const handleExport = async () => {
    const session = readStoredSession()
    if (!session) {
      setExportError("Unlock with the management password in an entry's Assets tab first.")
      return
    }
    setExporting(true)
    setExportError("")
    try {
      await exportBibliography(session.token)
    } catch (error) {
      if (error instanceof Error && error.message === "PRIVATE_SESSION_EXPIRED") {
        clearStoredSession()
        setExportError("Session expired. Unlock again in an entry's Assets tab.")
      } else {
        setExportError("Export failed.")
        console.error("Export failed:", error)
      }
    } finally {
      setExporting(false)
    }
  }

  const handleCopy = async (key: string, format: "typst" | "bibtex" | "apa" = "typst") => {
    try {
      if (format === "typst") {
        await navigator.clipboard.writeText(`@${key}`)
      } else {
        const cite = await getCiteFormat(key)
        await navigator.clipboard.writeText(cite[format] || "")
      }
      setCopiedKey(key)
      setTimeout(() => setCopiedKey(null), 2000)
    } catch (error) {
      console.error("Failed to copy:", error)
    }
  }

  return (
    <div className="min-h-screen bg-neutral-50">
      <header className="border-b border-neutral-200 bg-white">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-6 py-4">
          <div>
            <h1 className="font-serif text-xl font-semibold text-neutral-900">
              Bibliography Manager
            </h1>
            <p className="text-sm text-neutral-500">
              {total.toLocaleString()} entries
            </p>
          </div>
          <div className="flex items-center gap-3">
            {exportError && <p className="text-sm text-red-600">{exportError}</p>}
            <Button
              variant="outline"
              size="sm"
              onClick={handleExport}
              disabled={exporting}
            >
              <Download className="h-4 w-4" />
              {exporting ? "Exporting…" : "Export .bib"}
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-6 py-6">
        <div className="mb-6 flex items-center gap-4">
          <div className="relative flex-1">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-neutral-400" />
            <Input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search by title, author, key..."
              className="pl-10 font-mono"
            />
          </div>
          <Tabs value={view} onValueChange={(v) => setView(v as "table" | "card")}>
            <TabsList>
              <TabsTrigger value="table">
                <List className="h-4 w-4" />
              </TabsTrigger>
              <TabsTrigger value="card">
                <LayoutGrid className="h-4 w-4" />
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        {tagCounts.length > 0 && (
          <div className="mb-6 flex flex-wrap items-center gap-1.5">
            {visibleTags.map(({ tag, count }) => {
              const active = selectedTag === tag
              return (
                <button
                  key={tag}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setSelectedTag(active ? null : tag)}
                  className={
                    active
                      ? "rounded-full bg-amber-600 px-2.5 py-0.5 text-xs text-white"
                      : "rounded-full bg-amber-50 px-2.5 py-0.5 text-xs text-amber-800 hover:bg-amber-100"
                  }
                >
                  {tag}
                  <span className={active ? "ml-1 text-amber-100" : "ml-1 text-amber-500"}>
                    {count}
                  </span>
                </button>
              )
            })}
            {tagCounts.length > 16 && (
              <Button
                variant="link"
                size="sm"
                className="h-6 px-1 text-xs"
                onClick={() => setShowAllTags((current) => !current)}
              >
                {showAllTags ? "Fewer tags" : `All ${tagCounts.length} tags`}
              </Button>
            )}
          </div>
        )}

        {loading ? (
          <div className="flex h-64 items-center justify-center text-neutral-400">
            Loading...
          </div>
        ) : entries.length === 0 ? (
          <div className="flex h-64 flex-col items-center justify-center text-neutral-400">
            <p>No entries found</p>
            {(query || selectedTag) && (
              <Button
                variant="link"
                className="mt-2"
                onClick={() => {
                  setQuery("")
                  setSelectedTag(null)
                }}
              >
                Clear search
              </Button>
            )}
          </div>
        ) : view === "table" ? (
          <div className="rounded-lg border border-neutral-200 bg-white">
            <EntryTable
              entries={entries}
              onSelect={setSelectedEntry}
              onCopy={handleCopy}
            />
          </div>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {entries.map((entry, index) => (
              <EntryCard
                key={`${entry.key}-${entry.entry_type}-${index}`}
                entry={entry}
                onSelect={setSelectedEntry}
                onCopy={handleCopy}
              />
            ))}
          </div>
        )}

        {copiedKey && (
          <div className="fixed bottom-6 right-6 flex items-center gap-2 rounded-lg bg-neutral-900 px-4 py-2 text-sm text-white shadow-lg">
            <Check className="h-4 w-4" />
            Copied @{copiedKey}
          </div>
        )}
      </main>

      <EntryDialog
        key={selectedEntry?.key ?? "closed"}
        entry={selectedEntry}
        onClose={() => setSelectedEntry(null)}
        onCopy={handleCopy}
        onSaved={handleSaved}
      />
    </div>
  )
}
