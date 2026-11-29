import { notFound, redirect } from "next/navigation";

export default async function Page({ params, searchParams }: {
  params: Promise<{ section?: string[] }>;
  searchParams: Promise<{ draft?: string | string[] }>;
}) {
  const { section } = await params;
  if (section?.length === 1 && section[0] === "drafts") {
    const { draft } = await searchParams;
    redirect(typeof draft === "string" ? `/courses?draft=${encodeURIComponent(draft)}` : "/courses");
  }
  if (section?.length === 1 && section[0] === "submissions") redirect("/courses?tab=review");
  if (section && (section.length !== 1 || !["assistant", "schedule", "courses", "materials"].includes(section[0]))) notFound();
  return null;
}
