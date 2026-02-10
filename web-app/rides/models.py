from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator

class Driver(models.Model):
    """
    司机信息扩展表 (One-to-One with User)
    """
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='driver_profile')
    
    vehicle_type = models.CharField(
        max_length=30, 
        help_text="One of: Regular, Large, Premium"
    )
    
    vehicle_color = models.CharField(
        max_length=15,
        help_text="e.g. Red, Blue, Black"
    )
    
    license_plate = models.CharField(max_length=20)
    max_passengers = models.PositiveIntegerField(
        help_text="Maximum number of passengers (Regular<=4, Large/Premium<=6)",
    )
    
    # 特殊车辆信息，用于匹配 Ride 的 special_requests
    special_vehicle_info = models.TextField(
        blank=True, 
        null=True, 
        help_text="Optional special info (e.g. 'Large trunk'). If a ride has special_requests set, it must match this field exactly."
    )

    def __str__(self):
        return f"{self.user.username} - {self.vehicle_type} ({self.license_plate})"

class Ride(models.Model):
    """
    订单表 (核心表)
    """
    
    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        CONFIRMED = 'confirmed', 'Confirmed'
        CLOSED = 'closed', 'Closed'

    # === 基本信息 ===
    owner = models.ForeignKey(
        User, 
        on_delete=models.CASCADE, 
        related_name='owned_rides'
    )
    destination = models.CharField(max_length=255)
    arrival_time = models.DateTimeField()
    
    # Owner 的人数 (发起人自己带了几个人) 
    owner_party_size = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        default=1
    )

    # === 状态管理 ===
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN
    )
    
    # 司机 (初始为空，接单后填入) 
    # 注意：这里关联的是 User，也可以关联 Driver，关联 User 使用更方便，
    # 实际逻辑中可以通过 ride.driver.driver_profile 获取车辆信息
    driver = models.ForeignKey(
        User, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name='driven_rides'
    )

    is_sharable = models.BooleanField(default=False)
    
    vehicle_type_requested = models.CharField(
        max_length=30, 
        blank=True, 
        null=True,
        help_text="Optional specific vehicle type required by owner (Regular/Large/Premium)"
    )
    
    # 特殊请求 (Free-text) 
    # 司机接单限制: "must exactly match a driver's special vehicle info" 
    special_requests = models.TextField(
        blank=True, 
        null=True,
        help_text="Optional free-text. If set, a driver may only claim if it matches their special_vehicle_info exactly."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Ride to {self.destination} ({self.status})"

    @property
    def total_passengers(self):
        """
        计算当前订单总人数 = Owner人数 + 所有拼车人(Sharer)人数
        用于司机判断是否超载
        """
        sharer_count = sum(sharer.party_size for sharer in self.ridesharer_set.all())
        return self.owner_party_size + sharer_count


class RideSharer(models.Model):
    """
    拼车关联表 (Join Table)
    """
    ride = models.ForeignKey(Ride, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    
    # 拼车人自己的人数 
    party_size = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        default=1
    )

    class Meta:
        # 防止同一个人重复加入同一个订单
        unique_together = ('ride', 'user')

    def __str__(self):
        return f"{self.user.username} joined Ride {self.ride.id} (+{self.party_size})"