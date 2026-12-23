/* Source-backed examples are constructed and checked by the server. */
function addDemoDays(iso, count) {
  const date = new Date(`${iso}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + count);
  return date.toISOString().slice(0, 10);
}

async function openShowcaseTrip() {
  try {
    const trip = await apiPost('/api/trips/example', {});
    trip.id = crypto.randomUUID();
    trip.previous = null;
    selected = 0;
    save(total(trip));
    $('itinerary').scrollIntoView({behavior:'smooth'});
    toast('成都示例已打开：可逐项查看地点与票价来源');
  } catch (error) { toast(error.message || '示例暂不可用'); }
}

const plannerShowcase = $('showcase-trip-btn');
if (plannerShowcase) plannerShowcase.onclick = openShowcaseTrip;
const emptyShowcase = $('sample-trip-btn');
if (emptyShowcase) emptyShowcase.onclick = openShowcaseTrip;
