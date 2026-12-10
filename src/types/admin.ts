/** 管理后台侧边导航菜单项 */
export interface AdminNavItem {
  key: string
  label: string
}

/** 管理后台侧边导航分组（两级结构：组 → 菜单项） */
export interface AdminNavGroup {
  key: string
  label: string
  items: AdminNavItem[]
}
