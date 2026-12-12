import { carregarContasEmissao } from "@/lib/contasEmissao";
import { SugestaoConta } from "./SugestaoConta";

export const dynamic = "force-dynamic";

export default async function PaginaEmissao() {
  const { comSaldo, semSaldo, atualizado, hoje } = await carregarContasEmissao();

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">Sugestão de conta</h1>
        <p className="text-sm text-gray-500">
          Informe o programa, as milhas e os passageiros: as contas com saldo aparecem ordenadas pelo melhor
          encaixe, com os CPFs que sobram depois da emissão.
          {atualizado &&
            ` Saldos da Volly de ${new Date(atualizado).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}.`}
        </p>
      </div>
      <SugestaoConta contas={comSaldo} hoje={hoje} semSaldo={semSaldo} />
    </div>
  );
}
