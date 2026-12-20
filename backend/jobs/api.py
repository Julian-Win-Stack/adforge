from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.auth import signed_in
from adforge import file_store
from chat.models import sessions_visible_to

from .models import Job, ProductPhoto, Scene


class ProductPhotoSerializer(serializers.ModelSerializer[ProductPhoto]):
    url = serializers.SerializerMethodField()

    class Meta:
        model = ProductPhoto
        fields = ["position", "url", "source_url"]

    def get_url(self, photo: ProductPhoto) -> str:
        return file_store.url(photo.file)


class SceneSerializer(serializers.ModelSerializer[Scene]):
    class Meta:
        model = Scene
        fields = ["number", "line", "status"]


class JobSerializer(serializers.ModelSerializer[Job]):
    product_url = serializers.URLField(source="product.product_url", read_only=True)

    class Meta:
        model = Job
        fields = ["id", "product_url", "target_seconds", "status", "created_at"]


@api_view(["GET"])
def get_job(request: Request, job_id: str) -> Response:
    """The job, with its photos and its scenes. Progress and questions are told in the chat."""
    visible = Job.objects.select_related("product").filter(
        session__in=sessions_visible_to(signed_in(request))
    )
    job = get_object_or_404(visible, pk=job_id)
    return Response(
        {
            **JobSerializer(job).data,
            "photos": ProductPhotoSerializer(
                job.product.photos.filter(from_customer=False), many=True
            ).data,
            "scenes": SceneSerializer(job.scenes.all(), many=True).data,
        }
    )
