import OrganizationForm from "@/components/OrganizationForm";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";

export default function NewOrganizationPage() {
  return (
    <PageContainer narrow>
      <PageHeader
        title="Nueva organización"
        description="Solo SUPER_ADMIN puede crear organizaciones."
      />

      <OrganizationForm />
    </PageContainer>
  );
}
