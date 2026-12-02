import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { clinicLink } from '../api/clinicLinks';

export function PatientPreview({ patientId, onBack }: { patientId: number; onBack: () => void }) {
  const client = useQueryClient();
  const queryKey = ['demoPatient', patientId];
  const { data, isError, isPending } = useQuery({
    queryKey,
    queryFn: () => api.getDemoPatient(patientId),
  });
  const bookingUrl = clinicLink(data?.booking_url);
  const telegramUrl = clinicLink(data?.telegram_channel_url);
  const appointment = useMutation({
    mutationFn: () => api.requestDemoAppointment(patientId),
    onSuccess: ({ requested_at }) => {
      client.setQueryData<typeof data>(queryKey, (current) =>
        current && { ...current, appointment_requested_at: requested_at },
      );
      client.invalidateQueries({ queryKey: ['demoAppointments'] });
    },
  });

  return (
    <main className="mx-auto max-w-2xl space-y-5 px-4 py-8">
      <button type="button" onClick={onBack} className="text-sm font-semibold text-ilfa-teal underline">
        Вернуться к карточке администратора
      </button>
      <header>
        <p className="text-sm font-semibold text-ilfa-teal">Ильфа · Демо-кабинет</p>
        <h1 className="text-2xl font-bold text-ilfa-navy">Глазами пациента</h1>
        {data?.first_name && <p className="mt-1 text-sm text-slate-600">{data.first_name}</p>}
      </header>
      {isPending && <p role="status">Загружаем кабинет…</p>}
      {isError && <p role="alert">Не удалось открыть демо-кабинет.</p>}
      {data && (
        <>
          <section className="space-y-3 rounded-xl border border-teal-200 bg-teal-50 p-5">
            <h2 className="font-bold text-ilfa-navy">Напоминание от клиники</h2>
            <p className="whitespace-pre-wrap text-sm">{data.reminder || 'Новых напоминаний пока нет.'}</p>
            {data.appointment_requested_at || appointment.isSuccess ? (
              <p role="status" className="text-sm font-semibold text-ilfa-teal">
                Заявка передана администратору
              </p>
            ) : (
              <button type="button"
                onClick={() => appointment.mutate()}
                disabled={appointment.isPending}
                className="rounded-lg bg-ilfa-teal px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
              >
                {appointment.isPending ? 'Подаём заявку…' : 'Записаться на приём'}
              </button>
            )}
            {appointment.isError && <p role="alert" className="text-sm text-rose-800">Не удалось подать заявку. Попробуйте ещё раз.</p>}
            {(bookingUrl || telegramUrl) && (
              <div className="flex flex-wrap gap-4 text-sm font-semibold text-ilfa-teal">
                {bookingUrl && <a className="underline" href={bookingUrl} target="_blank" rel="noreferrer">Онлайн-запись клиники</a>}
                {telegramUrl && <a className="underline" href={telegramUrl} target="_blank" rel="noreferrer">Telegram-канал клиники</a>}
              </div>
            )}
          </section>
          <section className="rounded-xl border border-slate-200 bg-white p-5">
            <h2 className="font-bold text-ilfa-navy">Последние визиты</h2>
            {data.visits.length === 0 && <p className="mt-2 text-sm">Визитов с услугами пока нет.</p>}
            <ul className="divide-y divide-slate-100 text-sm">
              {data.visits.map((visit, index) => (
                <li key={`${visit.visit_date}-${index}`} className="flex flex-wrap gap-x-4 gap-y-1 py-2">
                  <time dateTime={visit.visit_date} className="font-semibold">{visit.visit_date}</time>
                  <span>{visit.categories.join(', ')}</span>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </main>
  );
}
