import type { UploadFile } from '@/api/endEffectors'

/** The files a picker chose, each by its path in the folder picked, or by its name where it was picked alone. */
export function filesPicked(files: FileList | null): UploadFile[] {
  return [...(files ?? [])].map((file) => ({ file, path: file.webkitRelativePath || file.name }))
}

/** Every file under `entry`, a file or a folder dropped, by its path from where it was dropped. */
async function filesUnder(entry: FileSystemEntry): Promise<UploadFile[]> {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject))
    return [{ file, path: entry.fullPath.replace(/^\//, '') }]
  }
  const reader = (entry as FileSystemDirectoryEntry).createReader()
  const found: UploadFile[] = []
  // A reader hands a folder over some entries at a time, and says it is done with none.
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject))
    if (batch.length === 0) return found
    for (const child of batch) found.push(...(await filesUnder(child)))
  }
}

/** The files of what was dropped: a folder's, each by its path in it, or the files themselves, a zip among them. */
export async function filesDropped(dropped: DataTransfer): Promise<UploadFile[]> {
  // Read off the drop before the first await, after which the browser has let the items go.
  const entries = [...dropped.items].flatMap((item) => {
    const entry = item.kind === 'file' ? item.webkitGetAsEntry() : null
    return entry ? [entry] : []
  })
  if (entries.length === 0) return filesPicked(dropped.files)
  return (await Promise.all(entries.map(filesUnder))).flat()
}
