import React, { useEffect, useRef } from 'react';
import * as echarts from 'echarts';
import type { EChartsOption } from 'echarts';

interface Props {
  option: EChartsOption;
  height?: number;
  onCategoryClick?: (name: string) => void;
}

export const EChartBox: React.FC<Props> = ({ option, height = 300, onCategoryClick }) => {
  const ref = useRef<HTMLDivElement>(null);
  const instance = useRef<echarts.ECharts>();

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const chart = echarts.init(element);
    instance.current = chart;
    const observer = new ResizeObserver(() => {
      if (element.clientWidth && element.clientHeight) chart.resize();
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      chart.dispose();
      instance.current = undefined;
    };
  }, []);

  useEffect(() => {
    instance.current?.setOption(option, { notMerge: true });
  }, [option]);

  useEffect(() => {
    const chart = instance.current;
    if (!chart || !onCategoryClick) return;
    const onClick = ({ name }: { name: string }) => onCategoryClick(name);
    chart.on('click', 'series.bar', onClick);
    return () => { chart.off('click', onClick); };
  }, [onCategoryClick]);

  return <div ref={ref} style={{ width: '100%', height }} />;
};
