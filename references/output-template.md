# Final summary template

Shown to the user in Brazilian Portuguese, without em dashes or arrows.
Include only the scopes that ran; list confirmed and skipped batches.

```
=== Relatório de manutenção ===
Escopos executados: <lista>

projects
  <repo>: branch alvo <nome>; <sincronizado | pulado (motivo)>; <N> branches mescladas apagadas; <N> mantidas sem merge; <N> arquivos não rastreados removidos | mantidos
  Worktrees ignoradas: <lista ou nenhuma>

claude
  Workspaces removidos: N
  Downloads: N MB
  Pasta de skills: <ok | itens do skills_sync>
  Cache e debug: N MB
  Caches de skills: N MB
  Cache de marketplace de plugins: N MB (se confirmado)
  Estado transitório (mais de N dias): N itens, N MB
  Arquivos órfãos removidos: N
  Resíduos de segredos em texto: <nenhum | caminhos>
  Caches do AppData: N MB
  Pastas temporárias antigas: N pastas, N MB

agents
  <agente>: N MB liberados; <itens pendentes de confirmação>

checks
  Repositórios: ok | <divergências>
  Segredos: ok | não configurado | <resíduos>
  Skills: ok | <atrasadas ou com alterações locais>

update-tools
  <skill>: atualizada | N commits baixados | pulada (alterações locais ou histórico divergente)
  <ferramenta>: vX.Y.Z (atual | N versões atrás, <url>)
  winget: N pacotes atualizados, N falhas

Espaço recuperado (variação de espaço livre): <drive>: N GB
Pendências que precisam da sua confirmação: <lista ou nenhuma>
```
