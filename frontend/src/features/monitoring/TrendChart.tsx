// One measure over time, one series, one axis. Loaded lazily so ECharts stays out of the
// main bundle (D-090). Colours: the validated reference blue (light #257de0 / dark #338ced);
// axes and grid follow the theme tokens (D-129).
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef } from 'react'
import { useThemeStore } from '@/stores/theme'

echarts.use([LineChart, GridComponent, TooltipComponent, CanvasRenderer])

export interface TrendPoint {
  at: string
  value: number | null
}

export default function TrendChart({
  points,
  label,
  format,
}: {
  points: TrendPoint[]
  label: string
  format: (v: number) => string
}) {
  const host = useRef<HTMLDivElement>(null)
  const theme = useThemeStore((s) => s.theme)
  useEffect(() => {
    if (!host.current) return
    const dark = theme === 'dark'
    // Axis ink and grid match the muted-foreground and border tokens (D-129).
    const ink = dark ? '#8b949e' : '#5f6873'
    const grid = dark ? '#232932' : '#e3e6ea'
    const line = dark ? '#338ced' : '#257de0'
    const chart = echarts.init(host.current, undefined, { renderer: 'canvas' })
    chart.setOption({
      animation: false,
      grid: { left: 56, right: 12, top: 12, bottom: 24 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'line', lineStyle: { color: ink } },
        valueFormatter: (v: unknown) => (typeof v === 'number' ? format(v) : '—'),
      },
      xAxis: {
        type: 'time',
        axisLine: { lineStyle: { color: grid } },
        axisLabel: { color: ink, fontSize: 11, hideOverlap: true },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        min: 0,
        axisLabel: { color: ink, fontSize: 11, formatter: (v: number) => format(v) },
        splitLine: { lineStyle: { color: grid } },
      },
      series: [
        {
          name: label,
          type: 'line',
          showSymbol: points.length < 3,
          symbolSize: 8,
          lineStyle: { width: 2, color: line },
          itemStyle: { color: line },
          connectNulls: false,
          data: points.map((p) => [p.at, p.value]),
        },
      ],
    })
    const resize = new ResizeObserver(() => chart.resize())
    resize.observe(host.current)
    return () => {
      resize.disconnect()
      chart.dispose()
    }
  }, [points, label, format, theme])
  return <div ref={host} className="h-40 w-full" role="img" aria-label={`${label} over time`} />
}
