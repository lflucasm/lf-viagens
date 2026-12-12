import { exigirAdmin, exigirColaborador } from "@/lib/auth";
import { carregarContasEmissao } from "@/lib/contasEmissao";
import { CENTRAL_SO_ADMIN } from "@/app/api/central/_central";
import { Central } from "./Central";

export const dynamic = "force-dynamic";

export default async function PaginaCentral() {
  await (CENTRAL_SO_ADMIN ? exigirAdmin() : exigirColaborador());
  const { comSaldo, semSaldo, hoje } = await carregarContasEmissao();
  return <Central contas={comSaldo} semSaldo={semSaldo} hoje={hoje} />;
}
