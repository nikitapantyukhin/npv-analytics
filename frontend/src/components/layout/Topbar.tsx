import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../../lib/api'
import { Select } from '../ui'

export function Topbar() {
  const portfolios = useQuery({queryKey: ['portfolios'], queryFn: () => api<{id: string; name: string}[]>('/portfolios')})
  const navigate = useNavigate()
  const location = useLocation()
  const current = location.pathname.startsWith('/portfolios/') ? location.pathname.split('/')[2] : ''
  const selected = portfolios.data?.find(portfolio => portfolio.id === current) || portfolios.data?.[0]
  return (
    <header className="h-[68px] min-h-[68px] bg-topbar/90 backdrop-blur border-b border-border flex items-center gap-4 px-7 max-md:px-4 sticky top-0 z-10">
      <div className="flex items-center gap-3 min-w-0">
        <span className="text-[10px] font-bold tracking-[0.14em] text-faint uppercase max-lg:hidden">Рабочее пространство</span>
        <span className="w-px h-5 bg-border-strong max-lg:hidden" />
        {selected ? <Select aria-label="Открыть портфель" className="max-w-[245px] text-xs" value={current || ''} onChange={event => navigate(`/portfolios/${event.target.value}`)}>
          <option value="" disabled>Открыть портфель</option>
          {portfolios.data?.map(portfolio => <option value={portfolio.id} key={portfolio.id}>{portfolio.name}</option>)}
        </Select> : <Link className="text-lime text-xs" to="/generator">Создать портфель</Link>}
      </div>
    </header>
  )
}
