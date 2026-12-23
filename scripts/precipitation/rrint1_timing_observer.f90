subroutine observe_interpol_rain(itime, kz, large_scale, convective, cover, temperature, water, &
    cloud_bottom, cloud_top, missing) bind(c, name='__wrap___interpol_mod_MOD_interpol_rain')
  ! Record each call of interpol_rain that the complete FLEXPART model makes (#212).
  ! The linker option --wrap routes the calls here. The original routine does the work with
  ! unchanged arguments, so the record holds the time that the model itself asks for.
  use com_mod, only: memtime, ldirect
  use interpol_mod, only: ix, jy, p1, p2, p3, p4
  implicit none
  integer :: itime, kz, cloud_bottom, cloud_top, missing
  real :: large_scale, convective, cover, temperature, water
  integer, save :: unit = 0
  interface
    subroutine original(itime, kz, large_scale, convective, cover, temperature, water, &
        cloud_bottom, cloud_top, missing) bind(c, name='__real___interpol_mod_MOD_interpol_rain')
      integer :: itime, kz, cloud_bottom, cloud_top, missing
      real :: large_scale, convective, cover, temperature, water
    end subroutine original
  end interface

  if (unit == 0) then
    open(newunit=unit, file='interpol-rain.txt', status='new')
    write(unit,'(a,1x,i0)') 'MODEL', ldirect
  endif
  call original(itime, kz, large_scale, convective, cover, temperature, water, &
    cloud_bottom, cloud_top, missing)
  write(unit,'(a,5(1x,i0),6(1x,es14.7))') 'CALL', itime, memtime(1:2), ix, jy, p1, p2, p3, p4, &
    large_scale, convective
end subroutine observe_interpol_rain
