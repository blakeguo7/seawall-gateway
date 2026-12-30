import { type ChangeEvent, type DragEvent, useCallback, useEffect, useRef, useState } from 'react'
import { ChevronRight, Download, File as FileIcon, Folder, FolderUp, Upload as UploadIcon } from 'lucide-react'
import { ApiError, api, downloadUrl, type Listing, upload } from '../api'
import { explain } from '../explain'
import { Confirm, Menu, Option, size, toast, when } from '../ui'

interface Upload { path: string; file: File }

const inside = (folder: string, name: string) => (folder ? `${folder}/${name}` : name)
const place = (path: string) => `#/files/${path.split('/').map(encodeURIComponent).join('/')}`

export function Files({ path }: { path: string }) {
  const [listing, setListing] = useState<Listing | null>(null)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [existing, setExisting] = useState<Upload[]>([])
  const [over, setOver] = useState(false)
  const files = useRef<HTMLInputElement>(null)
  const folder = useRef<HTMLInputElement>(null)

  const refresh = useCallback(() => {
    api.files(path).then((found) => { setListing(found); setError('') }, (problem) => setError(explain(problem)))
  }, [path])
  useEffect(refresh, [refresh])

  const send = async (uploads: Upload[], overwrite: boolean) => {
    const taken: Upload[] = []
    let failed = ''
    for (const [index, item] of uploads.entries()) {
      setProgress(uploads.length > 1 ? `上传中 ${index + 1}/${uploads.length}` : '上传中')
      try {
        await upload(item.path, item.file, overwrite)
      } catch (problem) {
        if (problem instanceof ApiError && problem.code === 'file_exists') taken.push(item)
        else failed = `${item.file.name}：${explain(problem)}`
      }
    }
    setProgress('')
    setExisting(taken)
    refresh()
    if (failed) toast(failed)
  }

  const chosen = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = [...(event.target.files ?? [])].map((file) => ({ path: inside(path, file.webkitRelativePath || file.name), file }))
    event.target.value = ''
    if (picked.length) void send(picked, false)
  }
  const dropped = (event: DragEvent) => {
    event.preventDefault()
    setOver(false)
    const picked = [...event.dataTransfer.items]
      .filter((item) => item.kind === 'file' && !item.webkitGetAsEntry()?.isDirectory)
      .flatMap((item) => item.getAsFile() ?? [])
      .map((file) => ({ path: inside(path, file.name), file }))
    if (picked.length) void send(picked, false)
    else toast('文件夹请用“上传”按钮选择')
  }

  const parts = path ? path.split('/') : []
  const entries = listing?.entries.filter((entry) => entry.name !== '.seawall') // Seawall's own, and nothing to look at
  const uploadMenu = (
    <Menu label="上传" className="solid" align="end" side="bottom" button={<><UploadIcon size={15} />{progress || '上传'}</>}>
      {(close) => (
        <>
          <Option icon={<FileIcon size={16} />} title="文件" onPick={() => { close(); files.current?.click() }} />
          <Option icon={<FolderUp size={16} />} title="文件夹" onPick={() => { close(); folder.current?.click() }} />
        </>
      )}
    </Menu>
  )
  return (
    <div className={`files ${over ? 'over' : ''}`} onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)} onDrop={dropped}>
      <div className="column">
        <header>
          <h1 className="grow">
            <a href="#/files">文件</a>
            {parts.map((name, i) => <span key={i}><ChevronRight size={18} /><a href={place(parts.slice(0, i + 1).join('/'))}>{name}</a></span>)}
          </h1>
          {uploadMenu}
        </header>
        <input ref={files} type="file" multiple hidden onChange={chosen} />
        <input ref={(input) => { folder.current = input; input?.setAttribute('webkitdirectory', '') }} type="file" hidden onChange={chosen} />
        {error && <p className="problem" role="alert">{error}</p>}
        {entries?.length === 0 && <p className="empty">暂无文件</p>}
        <ul>
          {entries?.map((entry) => {
            const row = (
              <>
                {entry.type === 'directory' ? <Folder size={18} /> : <FileIcon size={18} />}
                <span className="grow clip">{entry.name}</span>
                <span className="faint size">{size(entry.size)}</span>
                <span className="faint date">{when(entry.modified_at)}</span>
                {entry.type === 'file' ? <Download size={16} /> : <ChevronRight size={16} />}
              </>
            )
            return (
              <li key={entry.path}>
                {entry.type === 'directory'
                  ? <a href={place(entry.path)}>{row}</a>
                  : <a href={downloadUrl(entry.path)} download={entry.name} title={`下载 ${entry.name}`}>{row}</a>}
              </li>
            )
          })}
        </ul>
        {listing?.truncated && <p className="faint">仅显示部分文件</p>}
      </div>
      {existing.length > 0 && (
        <Confirm title={existing.length > 1 ? `替换 ${existing.length} 个文件？` : '替换文件？'} yes="替换" onNo={() => setExisting([])}
          onYes={() => { const again = existing; setExisting([]); void send(again, true) }}>
          {existing.slice(0, 5).map((item) => item.file.name).join('、')}{existing.length > 5 && ' 等'} 已存在。
        </Confirm>
      )}
    </div>
  )
}
