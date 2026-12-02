import React, { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { EChartBox } from '../components/EChartBox';
import { api, type ImportBatch } from '../api/client';
import { llmReasons } from '../api/llmReasons';

const REASONS: Record<string, string> = {
  UNKNOWN_EMPTY: 'Причина не указана',
  WARRANTY_OR_CONTROL: 'Контроль, гарантия или осмотр',
  FREE_CONSULT: 'Бесплатная консультация',
  PAYMENT_OR_DOCS: 'Оплата и документы',
  CANCELLED_OR_RESCHEDULED: 'Отмена или перенос записи',
  NO_SHOW: 'Неявка пациента',
};

const MODULES: Record<string, string> = {
  etl: 'Загрузка', analytics: 'Аналитика', ml: 'Прогноз', llm: 'Напоминания', pipeline: 'Обработка',
};
const EVENTS: Record<string, string> = {
  gigachat: 'Черновик GigaChat', gigachat_fallback: 'GigaChat недоступен',
  template_prefill: 'Шаблон для автоматической подготовки',
  ...Object.fromEntries(Object.entries(llmReasons).map(([code, label])=>['gigachat_fallback_' + code, label])),
  batch_committed: 'Визиты сохранены', upload_queued: 'Файл обработан',
  reclassified: 'Категории обновлены', marts_refreshed: 'Показатели обновлены',
  triggers_applied: 'Поводы для связи проверены', associations_refreshed: 'Переходы посчитаны',
  start: 'Запущено', scored: 'Прогнозы готовы', fallback_baseline: 'Рассчитана базовая оценка',
  unavailable: 'Недостаточно данных', template: 'Подготовлен шаблон', cache_hit: 'Черновик уже готов',
  completed: 'Завершено', retry: 'Повторная попытка',
};

function BatchRow({batch}: {batch: ImportBatch}) {
  const [open,setOpen]=useState(false);
  const errors=useQuery({queryKey:['import-errors',batch.batch_id],queryFn:()=>api.getImportErrors(batch.batch_id),enabled:open});
  return <article className="rounded border border-slate-200 p-3 text-sm">
    <strong>Партия №{batch.batch_id} · {batch.source==='ui_upload'?'Веб-интерфейс':'Входящая папка'}</strong>
    <p>{new Date(batch.started_at).toLocaleString('ru-RU')}</p>
    <p className="mt-1">Новых визитов: {batch.new_visits} · Повторов: {batch.duplicates} · Ошибок: {batch.error_count} · Пропущено: {batch.skipped_files} · Время: {Number(batch.duration_sec).toLocaleString('ru-RU')} с</p>
    {batch.error_count>0 && <details className="mt-2" onToggle={e=>setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer">Причины ошибок</summary>
      {errors.isPending && <p role="status">Загружаем диагностику…</p>}
      {errors.isError && <button type="button" className="ex-link" onClick={()=>errors.refetch()}>Повторить загрузку</button>}
      {errors.data && <div className="ex-table"><table><thead><tr><th>Код</th><th>Причина</th><th>Файлов</th><th>Примеры</th></tr></thead><tbody>
        {errors.data.items.map(row=><tr key={row.error_code}><td>{row.error_code}</td><td>{row.error_message}</td><td>{row.files}</td><td style={{overflowWrap:'anywhere'}}>{row.examples.join(', ')}</td></tr>)}
      </tbody></table></div>}
    </details>}
  </article>;
}

export const UploadMonitor: React.FC = () => {
  const qc = useQueryClient();
  const [progress, setProgress] = useState<number | null>(null);
  const [uploadResult, setUploadResult] = useState<string>('');

  const { data: logs } = useQuery({
    queryKey: ['etl-logs'],
    queryFn: api.getEtlLogs,
    refetchInterval: 10_000,
  });

  const batches = useQuery({queryKey:['import-batches'],queryFn:api.getImportBatches,refetchInterval:10_000});
  const { data: quality } = useQuery({ queryKey: ['data-quality'], queryFn: api.getDataQuality });

  const uploadMut = useMutation({
    mutationFn: async (input: File | File[]) => {
      if (!Array.isArray(input)) {
        const res = await api.uploadCards(input, setProgress);
        return {...res, ignored: res.skipped_files};
      }
      const cards = input;
      const size = (file: File) => /\.(xlsx?|html?)$/i.test(file.name) && !file.name.startsWith('~$') ? file.size : 0;
      const limit = 60 * 1024 * 1024;
      if (cards.some(f => size(f) > limit)) throw new Error('Размер одной карточки превышает 60 МиБ.');
      const summary = {new_visits: 0, elapsed_seconds: 0, statuses: {} as Record<string, number>, ignored: 0};
      for (let start = 0; start < cards.length;) {
        let end = start + 1, bytes = size(cards[start]);
        while (end < cards.length && end - start < 200 && bytes + size(cards[end]) <= limit) {
          bytes += size(cards[end++]);
        }
        try {
          const res = await api.uploadCards(cards.slice(start, end), p => setProgress(Math.floor((start * 100 + p * (end - start)) / cards.length)));
          summary.new_visits += res.new_visits;
          summary.ignored += res.skipped_files;
          summary.elapsed_seconds += res.elapsed_seconds;
          for (const [status, count] of Object.entries(res.statuses)) summary.statuses[status] = (summary.statuses[status] || 0) + count;
        } catch (err) {
          throw new Error(`Подтверждено карточек: ${start} из ${cards.length}. Папку можно выбрать повторно. ${String(err)}`);
        }
        start = end;
      }
      return summary;
    },
    onSuccess: (res) => {
      setUploadResult(
        `Новых визитов: ${res.new_visits} · Повторов: ${res.statuses.SKIPPED ?? 0} · Ошибок: ${res.statuses.ERROR ?? 0} · Пропущено: ${res.ignored} · ${res.elapsed_seconds.toFixed(1)} с`
      );

    },
    onSettled: () => { qc.invalidateQueries(); },
    onError: (err: Error) => setUploadResult(`Ошибка загрузки: ${err.message}`),
  });

  const onFile = (file?: File | File[]) => {
    if (file && !uploadMut.isPending) {
      setUploadResult('');
      setProgress(null);
      uploadMut.mutate(file);
    }
  };

  return (
    <div className="ex space-y-6">
      <header className="ex-heading"><h1>Качество данных</h1></header>
      <div className="rounded-xl border-2 border-dashed border-ilfa-teal/50 bg-white p-8 text-center shadow-sm"
           onDragOver={(e) => e.preventDefault()}
           onDrop={(e) => { e.preventDefault(); onFile(e.dataTransfer.files[0]); }}>
        <h2 className="text-lg font-bold text-ilfa-navy">Загрузка выгрузок МИС</h2>
        <p className="mt-1 text-sm text-slate-500">
          Выберите папку с вложенными карточками или перетащите отдельный файл XLS, XLSX, HTML, ZIP или RAR.
        </p>
        <div className="mt-4">
          <input
            type="file"
            accept=".xls,.xlsx,.html,.htm,.zip,.rar"
            disabled={uploadMut.isPending}
            onChange={(e) => { onFile(e.target.files?.[0]); e.target.value = ''; }}
            className="text-sm"
          />
          <label className="ml-3 inline-block cursor-pointer rounded bg-ilfa-teal px-4 py-2 text-sm font-semibold text-white focus-within:ring">
            Выбрать папку
            <input className="sr-only" type="file" multiple {...{webkitdirectory: ''}} disabled={uploadMut.isPending}
              onChange={e => { const files = Array.from(e.target.files || []); e.target.value = ''; if (files.length) onFile(files); }}/>
          </label>
        </div>
        {uploadMut.isPending && <div role="status" className="mt-3 text-sm font-semibold text-ilfa-teal">
          <progress aria-label="Загрузка файла" className="w-full max-w-xs" max={100} value={progress ?? undefined} />
          <p>{progress === 100 ? 'Обрабатываем визиты…' : 'Загружаем файл…'}</p>
        </div>}
        {uploadResult && <div role={uploadMut.isError ? "alert" : "status"} className={`mt-3 rounded-lg px-4 py-2 text-sm ${uploadMut.isError || uploadMut.data?.statuses.ERROR ? "bg-rose-50 text-rose-800" : "bg-ilfa-mint text-ilfa-navy"}`}>
          {uploadResult}
        </div>}
      </div>

      {!!logs?.pending_jobs && <p role="status" className="text-sm text-slate-600">Обновляем аналитику и прогнозы…</p>}
      {quality && <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <h3 className="font-semibold text-ilfa-navy">Пустые карточки</h3>
        <p className="text-sm">{quality.empty_visits.toLocaleString('ru-RU')} из {quality.total_visits.toLocaleString('ru-RU')} визитов · {(quality.total_visits ? 100 * quality.empty_visits / quality.total_visits : 0).toLocaleString('ru-RU', { maximumFractionDigits: 2 })}%</p>
        <p className="mt-1 text-sm text-slate-600">
          Платных визитов с услугами {quality.paid_visits.toLocaleString('ru-RU')} ·
          бесплатных с услугами {quality.free_with_services.toLocaleString('ru-RU')}
        </p>
        {quality.reasons.length > 0 && <EChartBox height={320} option={{
          tooltip: { trigger: 'item' },
          legend: { type: 'scroll', bottom: 0 },
          series: [{ type: 'pie', radius: ['38%', '67%'], center: ['50%', '43%'],
            label: { show: false }, data: quality.reasons.map(({ code, cards }) => ({
              name: REASONS[code] || 'Другая причина', value: cards,
            })) }],
        }} />}
      </section>}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <h3 className="mb-3 font-semibold text-ilfa-navy">Журнал загрузок</h3>
          <div className="space-y-2">
            {batches.isPending && <p role="status">Загружаем журнал…</p>}
            {batches.isError && <button type="button" className="ex-link" onClick={()=>batches.refetch()}>Повторить загрузку журнала</button>}
            {batches.data?.items.length===0 && <p>Пакетов импорта пока нет.</p>}
            {batches.data?.items.map(batch=><BatchRow key={batch.batch_id} batch={batch}/>)}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
          <h3 className="mb-3 font-semibold text-ilfa-navy">Обработка данных</h3>
          <div className="max-h-80 space-y-1.5 overflow-y-auto font-mono text-xs">
            {(logs?.recent_events || []).map((e) => (
              <div key={e.event_id} className="flex justify-between rounded bg-slate-50 px-2.5 py-1.5">
                <span><b>{MODULES[e.module] || 'Обработка'}</b> · {EVENTS[e.event] || 'Событие зарегистрировано'} {e.metric != null ? `(${e.metric})` : ''}</span>
                <span className="text-slate-500">{e.duration_ms} мс</span>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};
