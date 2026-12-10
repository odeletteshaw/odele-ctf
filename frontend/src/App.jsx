import { Routes, Route, Link, useLocation } from 'react-router-dom'
import { AppBar, Toolbar, Typography, Button, Box, Stack, Tooltip } from '@mui/material'
import SecurityIcon from '@mui/icons-material/Security'
import GroupIcon from '@mui/icons-material/Group'
import SettingsIcon from '@mui/icons-material/Settings'
import PsychologyIcon from '@mui/icons-material/Psychology'
import PlayPage from './pages/PlayPage.jsx'
import TeamPage from './pages/TeamPage.jsx'
import MemoryPage from './pages/MemoryPage.jsx'
import SessionPage from './pages/SessionPage.jsx'
import ConfigPage from './pages/ConfigPage.jsx'

export default function App() {
  const location = useLocation()
  return (
    <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}>
      <AppBar position="fixed" sx={{ zIndex: (t) => t.zIndex.drawer + 1 }}>
        <Toolbar sx={{ gap: 1 }}>
          <Button component={Link} to="/" color="inherit"
            sx={{ textTransform: 'none', mr: 2, p: 0.5, '&:hover': { bgcolor: 'action.hover' } }}>
            <SecurityIcon sx={{ mr: 1 }} />
            <Typography variant="h6" sx={{ fontWeight: 700 }}>Odele</Typography>
          </Button>
          <Box sx={{ flexGrow: 1 }} />
          {/* 右上角：团队与技能 + 配置管理 */}
          <Stack direction="row" spacing={0.5}>
            {[
              { path: '/team', label: '团队与技能', icon: <GroupIcon /> },
              { path: '/memory', label: '记忆', icon: <PsychologyIcon /> },
              { path: '/config', label: '配置管理', icon: <SettingsIcon /> },
            ].map((n) => {
              const active = location.pathname === n.path
              return (
                <Button key={n.path} component={Link} to={n.path} color="inherit"
                  startIcon={n.icon}
                  sx={{
                    whiteSpace: 'nowrap', px: 1.5,
                    opacity: active ? 1 : 0.72,
                    borderBottom: active ? '2px solid' : '2px solid transparent',
                  }}>
                  {n.label}
                </Button>
              )
            })}
          </Stack>
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ pt: '72px', px: 2, pb: 2 }}>
        <Routes>
          <Route path="/" element={<PlayPage />} />
          <Route path="/team" element={<TeamPage />} />
          <Route path="/memory" element={<MemoryPage />} />
          <Route path="/sessions/:id" element={<SessionPage />} />
          <Route path="/config" element={<ConfigPage />} />
        </Routes>
      </Box>
    </Box>
  )
}
