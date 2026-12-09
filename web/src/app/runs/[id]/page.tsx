import { RunDetail } from "./run-detail";

export default async function RunPage(props: PageProps<"/runs/[id]">) {
  const { id } = await props.params;
  return <RunDetail key={id} id={Number(id)} />;
}
