import { BrowserRouter, NavLink, Route, Routes } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { getConfig } from './api'
import type { ConfigView } from './types'
import { IconList, IconShield, IconUpload } from './Icons'
import UploadPage from './pages/UploadPage'
import ListPage from './pages/ListPage'
import DetailPage from './pages/DetailPage'

function Sidebar() {
  const [config, setConfig] = useState<ConfigView | null>(null)

  useEffect(() => {
    getConfig().then(setConfig).catch(() => setConfig(null))
  }, [])

  return (
    <aside className="sidebar">
      <NavLink to="/" className="brand">
        <span className="brand-mark">
          <IconShield size={20} />
        </span>
        <span className="brand-name">
          Invoice<em>Audit</em>
        </span>
      </NavLink>

      <nav aria-label="Primary">
        <NavLink to="/" end>
          <IconList size={17} />
          Invoices
        </NavLink>
        <NavLink to="/upload">
          <IconUpload size={17} />
          Upload
        </NavLink>
      </nav>

      <div className="sidebar-foot">
        {config && (
          <div className="config-card">
            <div className="config-model">{config.model}</div>
            <dl>
              <div>
                <dt>detail</dt>
                <dd>{config.image_detail}</dd>
              </div>
              <div>
                <dt>dpi</dt>
                <dd>{config.dpi}</dd>
              </div>
              <div>
                <dt>max iter</dt>
                <dd>{config.max_iterations}</dd>
              </div>
              <div>
                <dt>&tau;</dt>
                <dd>{config.confidence_threshold}</dd>
              </div>
            </dl>
          </div>
        )}
        <p className="tagline">deterministic verifier in the loop — money never touches a float</p>
      </div>
    </aside>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <div className="shell">
        <Sidebar />
        <main className="content">
          <Routes>
            <Route path="/" element={<ListPage />} />
            <Route path="/upload" element={<UploadPage />} />
            <Route path="/invoices/:id" element={<DetailPage />} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  )
}
