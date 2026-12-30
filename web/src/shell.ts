// What pages need from the frame around them.

import { createContext, useContext } from 'react'
import type { SavedKey } from './api'

export type SettingsTab = 'model' | 'network' | 'account'
export interface Shell {
  user: string
  saved: SavedKey
  setSaved: (key: SavedKey) => void
  openSettings: (tab: SettingsTab) => void
  refresh: () => void
}
export const ShellContext = createContext<Shell | null>(null)
export const useShell = () => useContext(ShellContext)!
