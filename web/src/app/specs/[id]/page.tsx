import { SpecDetail } from "./spec-detail";

export default async function SpecPage(props: PageProps<"/specs/[id]">) {
  const { id } = await props.params;
  return <SpecDetail id={Number(id)} />;
}
